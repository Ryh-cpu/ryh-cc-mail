-- RyhCC Mail – Strang Controlling (198): mandantenbezogenes Verbrauchs- und Kostencontrolling für die Betreiberkonsole.
--
-- Inhalt
--   1. Verbrauch je Organisation und Monat (ccm.usage_monthly) und je Tag (ccm.usage_daily, Anstiegserkennung), berechnet vom
--      Worker aus den bestehenden Tabellen (usage_ledger, send_jobs, ai_usage, attachments, media, mailboxes, …). Laufender
--      Monat wird fortgeschrieben, abgeschlossene Monate eingefroren (ccm.ctl_org_months.frozen, Trigger sperrt Änderungen).
--   2. Einkaufspreise (ccm.cost_prices) und Wechselkurse (ccm.fx_rates): versioniert über valid_from, nie überschrieben
--      (Trigger ccm.ctl_immutable), Verlauf bleibt vollständig.
--   3. Verkaufsseite: ccm.plans/ccm.addons erweitert (visibility, bookable – bookable ist per CHECK immer false),
--      Preisversionen ccm.plan_prices/ccm.addon_prices (je Währung, Region, Intervall), individuelle Vereinbarungen
--      ccm.org_price_agreements. Mandanten sehen Preise erst nach ausdrücklicher Freigabe (released_at/released_by).
--      Enthaltene Kontingente sind die bestehenden Tarifgrenzen (plans.monthly_cap, max_members, …) – keine Doppelung.
--   4. Kosten- und Ergebnisrechnung je Organisation/Tarif/Monat (ccm.ctl_pnl), tatsächliche Anbieterkosten
--      (ccm.provider_invoices) im Vergleich.
--   5. Warnungen (ccm.ctl_alerts): unwirtschaftlich, ungewöhnlicher Anstieg, Kontingent; Schwellen versioniert (ccm.ctl_config).
--
-- Geld: immer ganzzahlig. Verkaufspreise und Rechnungen in der kleinsten Einheit der Währung (amount_minor), Stückpreise des
-- Einkaufs in Mikro-Einheiten (unit_price_micros = 10^-6 Währungseinheiten), Wechselkurse numeric. Zwischenrechnung exakt in
-- numeric, gerundet wird je Berichtszeile auf die kleinste Einheit der Berichtswährung (round = kaufmännisch, ab ,5 vom Nullpunkt
-- weg). Summen sind Summen der gerundeten Zeilen. Kein float.
--
-- Zugriff: keine Rechte für ccm_app/ccm_worker auf die Tabellen. Betreiber über ccm.admin_ctl_read/ccm.admin_ctl_write
-- (Prüfung ccm.op_auth wie 090, Protokoll ccm.op_log); Worker über ccm.ctl_collect_due; Mandant nur ccm.org_plan_price
-- (freigegebene Preise der eigenen Organisation).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Währungen (ISO 4217, Nachkommastellen)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ctl_currencies (
  code text PRIMARY KEY CHECK (code ~ '^[A-Z]{3}$'),
  minor_units int NOT NULL CHECK (minor_units BETWEEN 0 AND 4));
INSERT INTO ccm.ctl_currencies(code, minor_units) VALUES
  ('EUR', 2), ('USD', 2), ('GBP', 2), ('CHF', 2), ('VND', 0), ('JPY', 0), ('SEK', 2), ('NOK', 2), ('DKK', 2), ('PLN', 2),
  ('CZK', 2), ('SGD', 2), ('THB', 2), ('AUD', 2), ('CAD', 2)
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Unveränderlichkeit: UPDATE nur der in TG_ARGV genannten Spalten und nur, solange sie leer sind; DELETE nie.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ctl_immutable() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE cols text[] := coalesce(TG_ARGV, '{}'::text[]); o jsonb; n jsonb; c text;
BEGIN
  IF TG_OP = 'DELETE' THEN PERFORM ccm.fail('append_only'); END IF;
  o := to_jsonb(OLD); n := to_jsonb(NEW);
  IF (n - cols) IS DISTINCT FROM (o - cols) THEN PERFORM ccm.fail('append_only'); END IF;
  FOREACH c IN ARRAY cols LOOP
    IF coalesce(o->c, 'null'::jsonb) <> 'null'::jsonb AND (o->c) IS DISTINCT FROM (n->c) THEN PERFORM ccm.fail('append_only'); END IF;
  END LOOP;
  RETURN NEW;
END $f$;

-- =====================================================================================================
-- 1 Verbrauch
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ctl_org_months (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  month date NOT NULL CHECK (month = date_trunc('month', month::timestamp)::date),
  plan_id text,                                   -- Tarif im Monat (letzte Berechnung im laufenden Monat)
  addons text[] NOT NULL DEFAULT '{}',             -- aktive Zusatzpakete (letzte Berechnung im laufenden Monat)
  org_status text,
  computed_at timestamptz,
  frozen boolean NOT NULL DEFAULT false,
  frozen_at timestamptz,
  PRIMARY KEY (org_id, month));

CREATE TABLE IF NOT EXISTS ccm.usage_monthly (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  month date NOT NULL CHECK (month = date_trunc('month', month::timestamp)::date),
  metric text NOT NULL CHECK (metric ~ '^[a-z][a-z0-9_]{1,59}$'),
  dimension text NOT NULL DEFAULT '' CHECK (length(dimension) <= 60),
  quantity bigint NOT NULL CHECK (quantity >= 0),
  -- ledger (Verbrauchsbuch), db (Bestand), ai_usage, mailserver (Mailserver-Abgleich), partial (Teil unbekannt), unavailable (nicht messbar, 0)
  source text NOT NULL CHECK (source IN ('ledger','db','ai_usage','mailserver','partial','unavailable')),
  computed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, month, metric, dimension));

CREATE TABLE IF NOT EXISTS ccm.usage_daily (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  day date NOT NULL,
  metric text NOT NULL CHECK (metric ~ '^[a-z][a-z0-9_]{1,59}$'),
  dimension text NOT NULL DEFAULT '' CHECK (length(dimension) <= 60),
  quantity bigint NOT NULL CHECK (quantity >= 0),   -- Flussgröße: Zuwachs des Tages; Bestandsgröße: Stand
  mtd bigint CHECK (mtd >= 0),                       -- Flussgröße: Monatsstand zum letzten Lauf des Tages
  source text NOT NULL,
  computed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, day, metric, dimension));

-- Eingefrorene Monate sind unveränderlich
CREATE OR REPLACE FUNCTION ccm.ctl_frozen_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE o text; m date;
BEGIN
  IF TG_OP = 'DELETE' THEN o := OLD.org_id; m := OLD.month; ELSE o := NEW.org_id; m := NEW.month; END IF;
  IF EXISTS (SELECT 1 FROM ccm.ctl_org_months c WHERE c.org_id = o AND c.month = m AND c.frozen) THEN
    PERFORM ccm.fail('invalid_state', '{"reason": "month_frozen"}');
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS usage_monthly_frozen ON ccm.usage_monthly;
CREATE TRIGGER usage_monthly_frozen BEFORE INSERT OR UPDATE OR DELETE ON ccm.usage_monthly
  FOR EACH ROW EXECUTE FUNCTION ccm.ctl_frozen_guard();

-- =====================================================================================================
-- 2 Einkauf: Preise, Wechselkurse, Einstellungen/Schwellen (alle versioniert, nur ergänzen)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.cost_prices (
  price_id bigserial PRIMARY KEY,
  cost_type text NOT NULL CHECK (cost_type IN ('storage_gb_month','mail_regular_1000','mail_marketing_1000','mail_system_1000',
                                               'mail_received_1000','ai_tokens_in_1m','ai_tokens_out_1m','translation_tokens_1m',
                                               'domain_month','mailbox_month','payment','infrastructure_month','other_month')),
  dimension text NOT NULL DEFAULT '' CHECK (dimension ~ '^([a-z0-9][a-z0-9._-]{0,59})?$'),   -- Modell (KI) bzw. Name (Fix-/sonstige Kosten)
  currency text NOT NULL REFERENCES ccm.ctl_currencies(code),
  unit_price_micros bigint NOT NULL CHECK (unit_price_micros BETWEEN 0 AND 1000000000000000),  -- je Einheit; payment: Fixbetrag je Zahlung
  percent_bp int CHECK (percent_bp BETWEEN 0 AND 10000),                                       -- nur payment (Basispunkte)
  allocation text CHECK (allocation IN ('equal','storage','sending','direct')),                -- nur Fix-/sonstige Kosten
  org_id text REFERENCES ccm.orgs(org_id),                                                     -- nur allocation = direct
  label text CHECK (length(label) <= 120),
  valid_from date NOT NULL,
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((cost_type = 'payment') = (percent_bp IS NOT NULL)),
  CHECK ((cost_type IN ('infrastructure_month','other_month')) = (allocation IS NOT NULL)),
  CHECK ((allocation IS NOT DISTINCT FROM 'direct') = (org_id IS NOT NULL)));
CREATE INDEX IF NOT EXISTS cost_prices_type ON ccm.cost_prices(cost_type, dimension, valid_from);

CREATE TABLE IF NOT EXISTS ccm.fx_rates (
  rate_id bigserial PRIMARY KEY,
  base text NOT NULL REFERENCES ccm.ctl_currencies(code),
  quote text NOT NULL REFERENCES ccm.ctl_currencies(code),
  rate numeric(24,12) NOT NULL CHECK (rate > 0),        -- 1 base = rate quote
  valid_from date NOT NULL,
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (base <> quote));
CREATE INDEX IF NOT EXISTS fx_rates_pair ON ccm.fx_rates(base, quote, valid_from DESC);

CREATE TABLE IF NOT EXISTS ccm.ctl_config (
  id bigserial PRIMARY KEY,
  key text NOT NULL CHECK (key IN ('report_currency','ai_default_model','threshold_unprofitable','threshold_increase','threshold_quota')),
  value jsonb NOT NULL,
  valid_from timestamptz NOT NULL DEFAULT now(),
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- 3 Verkauf: Tarife/Zusatzpakete erweitern, Preisversionen, individuelle Vereinbarungen, Preisprofil je Organisation
-- =====================================================================================================
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'private'
  CHECK (visibility IN ('public','private','individual'));
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS bookable boolean NOT NULL DEFAULT false CHECK (bookable = false);   -- keine Buchung
ALTER TABLE ccm.addons ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'private'
  CHECK (visibility IN ('public','private','individual'));
ALTER TABLE ccm.addons ADD COLUMN IF NOT EXISTS bookable boolean NOT NULL DEFAULT false CHECK (bookable = false);

CREATE TABLE IF NOT EXISTS ccm.plan_prices (
  price_id bigserial PRIMARY KEY,
  plan_id text NOT NULL REFERENCES ccm.plans(plan_id),
  plan_version int NOT NULL,                       -- Tarifversion (Grenzen/Funktionen) beim Anlegen, zur Nachvollziehbarkeit
  currency text NOT NULL REFERENCES ccm.ctl_currencies(code),
  region text NOT NULL DEFAULT '*' CHECK (region ~ '^(\*|[A-Z]{2}|[a-z][a-z0-9_-]{1,29})$'),
  billing_interval text NOT NULL CHECK (billing_interval IN ('month','year')),
  amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 0 AND 10000000000000),
  valid_from date NOT NULL,
  released_at timestamptz, released_by text,
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((released_at IS NULL) = (released_by IS NULL)));
CREATE INDEX IF NOT EXISTS plan_prices_plan ON ccm.plan_prices(plan_id, currency, region, billing_interval, valid_from);

CREATE TABLE IF NOT EXISTS ccm.addon_prices (
  price_id bigserial PRIMARY KEY,
  addon_id text NOT NULL REFERENCES ccm.addons(addon_id),
  currency text NOT NULL REFERENCES ccm.ctl_currencies(code),
  region text NOT NULL DEFAULT '*' CHECK (region ~ '^(\*|[A-Z]{2}|[a-z][a-z0-9_-]{1,29})$'),
  billing_interval text NOT NULL CHECK (billing_interval IN ('month','year')),
  amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 0 AND 10000000000000),
  valid_from date NOT NULL,
  released_at timestamptz, released_by text,
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((released_at IS NULL) = (released_by IS NULL)));
CREATE INDEX IF NOT EXISTS addon_prices_addon ON ccm.addon_prices(addon_id, currency, region, billing_interval, valid_from);

-- Individuelle Vereinbarung (ersetzt den Tarifpreis, solange aktiv). active = false beendet sie ab valid_from.
-- Individuelle Kontingente: weiterhin über org_limits (monthly_cap_override …) und org_feature_overrides (keine Doppelung).
CREATE TABLE IF NOT EXISTS ccm.org_price_agreements (
  agreement_id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  plan_id text REFERENCES ccm.plans(plan_id),
  active boolean NOT NULL DEFAULT true,
  currency text REFERENCES ccm.ctl_currencies(code),
  billing_interval text CHECK (billing_interval IN ('month','year')),
  amount_minor bigint CHECK (amount_minor BETWEEN 0 AND 10000000000000),
  valid_from date NOT NULL,
  note text CHECK (length(note) <= 500),
  released_at timestamptz, released_by text,
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (NOT active OR (currency IS NOT NULL AND billing_interval IS NOT NULL AND amount_minor IS NOT NULL)),
  CHECK ((released_at IS NULL) = (released_by IS NULL)));
CREATE INDEX IF NOT EXISTS org_price_agreements_org ON ccm.org_price_agreements(org_id, valid_from);

CREATE TABLE IF NOT EXISTS ccm.ctl_org_pricing (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  region text NOT NULL DEFAULT '*' CHECK (region ~ '^(\*|[A-Z]{2}|[a-z][a-z0-9_-]{1,29})$'),
  currency text REFERENCES ccm.ctl_currencies(code),          -- NULL = Berichtswährung
  updated_by text NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- 4 Tatsächliche Anbieterkosten
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.provider_invoices (
  invoice_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider text NOT NULL CHECK (provider ~ '^[A-Za-z0-9][A-Za-z0-9 ._&-]{0,59}$'),
  reference text CHECK (length(reference) <= 100),
  period_start date NOT NULL,
  period_end date NOT NULL,
  amount_minor bigint NOT NULL CHECK (amount_minor BETWEEN 0 AND 10000000000000),
  currency text NOT NULL REFERENCES ccm.ctl_currencies(code),
  cost_type text NOT NULL CHECK (cost_type IN ('storage_gb_month','mail_regular_1000','mail_marketing_1000','mail_system_1000',
                                               'mail_received_1000','ai_tokens_in_1m','ai_tokens_out_1m','translation_tokens_1m',
                                               'domain_month','mailbox_month','payment','infrastructure_month','other_month')),
  allocation text NOT NULL CHECK (allocation IN ('equal','storage','sending','direct')),
  org_id text REFERENCES ccm.orgs(org_id),
  note text CHECK (length(note) <= 500),
  created_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  created_at timestamptz NOT NULL DEFAULT now(),
  voided_at timestamptz, voided_by text, void_reason text CHECK (length(void_reason) <= 500),
  CHECK (period_end >= period_start AND period_end - period_start <= 400),
  CHECK ((allocation = 'direct') = (org_id IS NOT NULL)),
  CHECK ((voided_at IS NULL) = (voided_by IS NULL)));
CREATE INDEX IF NOT EXISTS provider_invoices_period ON ccm.provider_invoices(period_start, period_end);

-- =====================================================================================================
-- 5 Warnungen (eine offene je Organisation/Art/Kennzahl; geschlossene gelten für ihren Zeitraum)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ctl_alerts (
  alert_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('unprofitable','increase','quota')),
  metric text NOT NULL DEFAULT '' CHECK (length(metric) <= 80),
  period text NOT NULL CHECK (period ~ '^\d{4}-\d{2}(-\d{2})?$'),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','closed')),
  details jsonb NOT NULL DEFAULT '{}'::jsonb,
  count int NOT NULL DEFAULT 1,
  first_seen timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now(),
  acknowledged_by text, acknowledged_at timestamptz,
  closed_by text, closed_at timestamptz, close_reason text CHECK (length(close_reason) <= 500));
CREATE UNIQUE INDEX IF NOT EXISTS ctl_alerts_one_open ON ccm.ctl_alerts(org_id, kind, metric) WHERE status <> 'closed';
CREATE INDEX IF NOT EXISTS ctl_alerts_status ON ccm.ctl_alerts(status, last_seen DESC);

-- Unveränderlichkeit
DROP TRIGGER IF EXISTS cost_prices_immutable ON ccm.cost_prices;
CREATE TRIGGER cost_prices_immutable BEFORE UPDATE OR DELETE ON ccm.cost_prices FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable();
DROP TRIGGER IF EXISTS fx_rates_immutable ON ccm.fx_rates;
CREATE TRIGGER fx_rates_immutable BEFORE UPDATE OR DELETE ON ccm.fx_rates FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable();
DROP TRIGGER IF EXISTS ctl_config_immutable ON ccm.ctl_config;
CREATE TRIGGER ctl_config_immutable BEFORE UPDATE OR DELETE ON ccm.ctl_config FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable();
DROP TRIGGER IF EXISTS plan_prices_immutable ON ccm.plan_prices;
CREATE TRIGGER plan_prices_immutable BEFORE UPDATE OR DELETE ON ccm.plan_prices
  FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable('released_at', 'released_by');
DROP TRIGGER IF EXISTS addon_prices_immutable ON ccm.addon_prices;
CREATE TRIGGER addon_prices_immutable BEFORE UPDATE OR DELETE ON ccm.addon_prices
  FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable('released_at', 'released_by');
DROP TRIGGER IF EXISTS org_price_agreements_immutable ON ccm.org_price_agreements;
CREATE TRIGGER org_price_agreements_immutable BEFORE UPDATE OR DELETE ON ccm.org_price_agreements
  FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable('released_at', 'released_by');
DROP TRIGGER IF EXISTS provider_invoices_immutable ON ccm.provider_invoices;
CREATE TRIGGER provider_invoices_immutable BEFORE UPDATE OR DELETE ON ccm.provider_invoices
  FOR EACH ROW EXECUTE FUNCTION ccm.ctl_immutable('voided_at', 'voided_by', 'void_reason');

-- RLS: Tabellen mit org_id zusätzlich mit tenant-Policy (wie 090); Zugriff ohnehin nur über Funktionen
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ctl_org_months','usage_monthly','usage_daily','org_price_agreements','ctl_org_pricing','ctl_alerts'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['ctl_currencies','cost_prices','fx_rates','ctl_config','plan_prices','addon_prices','provider_invoices'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
REVOKE ALL ON ccm.ctl_currencies, ccm.ctl_org_months, ccm.usage_monthly, ccm.usage_daily, ccm.cost_prices, ccm.fx_rates,
  ccm.ctl_config, ccm.plan_prices, ccm.addon_prices, ccm.org_price_agreements, ccm.ctl_org_pricing, ccm.provider_invoices,
  ccm.ctl_alerts FROM PUBLIC;

-- =====================================================================================================
-- Hilfsfunktionen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ctl_date(_v text) RETURNS date LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
BEGIN
  IF _v IS NULL OR _v !~ '^\d{4}-\d{2}-\d{2}$' THEN RETURN NULL; END IF;
  IF left(_v, 4)::int NOT BETWEEN 2000 AND 2100 THEN RETURN NULL; END IF;
  RETURN _v::date;
EXCEPTION WHEN others THEN RETURN NULL;
END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_month(_v text) RETURNS date LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
BEGIN
  IF _v IS NULL OR _v !~ '^\d{4}-\d{2}$' THEN RETURN NULL; END IF;
  RETURN ccm.ctl_date(_v || '-01');
END $f$;

-- Ganzzahl aus JSON (keine Dezimalstellen, kein Exponent) innerhalb der Grenzen, sonst NULL
CREATE OR REPLACE FUNCTION ccm.ctl_int(_j jsonb, _min numeric, _max numeric) RETURNS bigint
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE WHEN jsonb_typeof(_j) = 'number' AND _j::text ~ '^-?\d{1,18}$' AND _j::text::numeric BETWEEN _min AND _max
              THEN _j::text::bigint END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_str(_j jsonb, _re text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE WHEN jsonb_typeof(_j) = 'string' AND (_j #>> '{}') ~ _re THEN _j #>> '{}' END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_exp(_cur text) RETURNS int LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT coalesce((SELECT minor_units FROM ccm.ctl_currencies WHERE code = _cur), 2) $f$;

-- Einstellung zum Zeitpunkt (letzte Version mit valid_from <= _at), sonst Standard
CREATE OR REPLACE FUNCTION ccm.ctl_cfg_default(_key text) RETURNS jsonb LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE _key
    WHEN 'report_currency' THEN '"EUR"'::jsonb
    WHEN 'ai_default_model' THEN '"claude-sonnet-5-5"'::jsonb
    WHEN 'threshold_unprofitable' THEN '{"min_contribution_minor": 0, "min_margin_bp": null, "include_zero_revenue": true}'::jsonb
    WHEN 'threshold_increase' THEN '{"factor_bp": 30000, "window_days": 7, "window_months": 3, "min_quantity": 100,
        "metrics": ["emails_sent_regular", "emails_sent_marketing", "emails_system_automation", "emails_system_event",
                    "emails_received", "ai_tokens_in", "ai_tokens_out", "translation_tokens", "storage_total_bytes", "contacts",
                    "migration_bytes"]}'::jsonb
    WHEN 'threshold_quota' THEN '{"warn_bp": 8000}'::jsonb END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_cfg(_key text, _at timestamptz DEFAULT now()) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT coalesce((SELECT c.value FROM ccm.ctl_config c WHERE c.key = _key AND c.valid_from <= _at
                    ORDER BY c.valid_from DESC, c.id DESC LIMIT 1), ccm.ctl_cfg_default(_key)) $f$;

-- Versionen (id, gültig ab) → Tage je Version im Monat _m. Gleiches gültig_ab: die zuletzt angelegte (höchste id) gilt.
CREATE OR REPLACE FUNCTION ccm.ctl_segments(_ids bigint[], _froms date[], _m date) RETURNS TABLE(id bigint, days int)
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  WITH b AS (SELECT (_m + interval '1 month')::date AS m1),
  v AS (SELECT DISTINCT ON (x.f) x.i, x.f FROM unnest(_ids, _froms) AS x(i, f), b WHERE x.f < b.m1 ORDER BY x.f, x.i DESC),
  w AS (SELECT v.i, v.f, lead(v.f) OVER (ORDER BY v.f) AS nxt FROM v)
  SELECT w.i, (least(coalesce(w.nxt, b.m1), b.m1) - greatest(w.f, _m))::int
    FROM w, b WHERE least(coalesce(w.nxt, b.m1), b.m1) > greatest(w.f, _m) $f$;

-- Wechselkurs von _from nach _to zum Stichtag (direkt, sonst Kehrwert der Gegenrichtung); NULL = keiner hinterlegt
CREATE OR REPLACE FUNCTION ccm.ctl_fx(_from text, _to text, _at date) RETURNS numeric
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE r numeric;
BEGIN
  IF _from = _to THEN RETURN 1; END IF;
  SELECT x.rate INTO r FROM ccm.fx_rates x WHERE x.base = _from AND x.quote = _to AND x.valid_from <= _at
   ORDER BY x.valid_from DESC, x.rate_id DESC LIMIT 1;
  IF r IS NOT NULL THEN RETURN r; END IF;
  SELECT 1 / x.rate INTO r FROM ccm.fx_rates x WHERE x.base = _to AND x.quote = _from AND x.valid_from <= _at
   ORDER BY x.valid_from DESC, x.rate_id DESC LIMIT 1;
  RETURN r;
END $f$;

-- Monatsbetrag in Mikro-Einheiten der Währung (Jahrespreis / 12, exakt)
CREATE OR REPLACE FUNCTION ccm.ctl_monthly_micros(_amount_minor bigint, _interval text, _cur text) RETURNS numeric
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT _amount_minor::numeric * power(10::numeric, 6 - ccm.ctl_exp(_cur)) / CASE WHEN _interval = 'year' THEN 12 ELSE 1 END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_qty(_org text, _m date, _metric text, _dim text DEFAULT '') RETURNS bigint
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT coalesce((SELECT u.quantity FROM ccm.usage_monthly u
                    WHERE u.org_id = _org AND u.month = _m AND u.metric = _metric AND u.dimension = _dim), 0) $f$;

-- =====================================================================================================
-- Erfassung
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ctl_put(_org text, _m date, _metric text, _dim text, _q bigint, _src text) RETURNS int
LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  INSERT INTO ccm.usage_monthly AS u (org_id, month, metric, dimension, quantity, source)
  VALUES (_org, _m, _metric, coalesce(_dim, ''), greatest(coalesce(_q, 0), 0), _src)
  ON CONFLICT (org_id, month, metric, dimension) DO UPDATE
     SET quantity = excluded.quantity, source = excluded.source, computed_at = now()
   WHERE (u.quantity, u.source) IS DISTINCT FROM (excluded.quantity, excluded.source);
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_put_daily(_org text, _day date, _metric text, _q bigint, _flow boolean, _src text) RETURNS void
LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE prev bigint;
BEGIN
  IF _flow THEN
    SELECT d.mtd INTO prev FROM ccm.usage_daily d
     WHERE d.org_id = _org AND d.metric = _metric AND d.dimension = '' AND d.day < _day
       AND d.day >= date_trunc('month', _day::timestamp)::date ORDER BY d.day DESC LIMIT 1;
  END IF;
  INSERT INTO ccm.usage_daily AS u (org_id, day, metric, dimension, quantity, mtd, source)
  VALUES (_org, _day, _metric, '', CASE WHEN _flow THEN greatest(coalesce(_q, 0) - coalesce(prev, 0), 0) ELSE greatest(coalesce(_q, 0), 0) END,
          CASE WHEN _flow THEN greatest(coalesce(_q, 0), 0) END, _src)
  ON CONFLICT (org_id, day, metric, dimension) DO UPDATE
     SET quantity = excluded.quantity, mtd = excluded.mtd, source = excluded.source, computed_at = now();
END $f$;

-- Berechnet den Monat _m einer Organisation. Laufender Monat: alle Kennzahlen + Tagesstand. Vergangener Monat: Flussgrößen
-- exakt nach Monatsgrenzen neu, Bestände bleiben auf dem letzten Stand im Monat; danach eingefroren. -> Zahl geänderter Zeilen
CREATE OR REPLACE FUNCTION ccm.ctl_collect_org(_org text, _m date) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cur_m date := date_trunc('month', now() AT TIME ZONE 'UTC')::date;
        today date := (now() AT TIME ZONE 'UTC')::date;
        m0 timestamptz; m1 timestamptz; running boolean; o ccm.orgs; om ccm.ctl_org_months;
        n int := 0; vals jsonb; src jsonb; k text; r record; mb_src text;
        flow text[] := ARRAY['emails_sent_regular','emails_sent_marketing','emails_system_automation','emails_system_event',
                             'emails_system_other','emails_received','automation_runs','event_mailings','ai_requests','ai_tokens_in',
                             'ai_tokens_out','translation_tokens','migration_bytes','migration_messages','tracking_events',
                             'delivery_events','attachments_added_count','attachments_added_bytes'];
BEGIN
  IF _m IS NULL OR _m <> date_trunc('month', _m::timestamp)::date OR _m > cur_m THEN
    PERFORM ccm.fail('invalid', '{"fields": {"month": "invalid"}}');
  END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  running := _m = cur_m;
  m0 := _m::timestamp AT TIME ZONE 'UTC';
  m1 := (_m + interval '1 month')::timestamp AT TIME ZONE 'UTC';
  INSERT INTO ccm.ctl_org_months(org_id, month, plan_id, org_status) VALUES (_org, _m, o.plan_id, o.status) ON CONFLICT DO NOTHING;
  SELECT * INTO om FROM ccm.ctl_org_months WHERE org_id = _org AND month = _m FOR UPDATE;
  IF om.frozen THEN RETURN 0; END IF;

  -- Versand und Empfang aus dem Verbrauchsbuch (Empfänger je Sendung); Art über Kampagne/Automation/Veranstaltung/Systemmail
  WITH x AS (
    SELECT l.quantity::bigint AS q,
           CASE WHEN l.kind = 'email_received' THEN 'received'
                WHEN sm.mail_id IS NOT NULL THEN 'other'
                WHEN j.campaign_id IS NOT NULL THEN 'marketing'
                WHEN m.automation_id IS NOT NULL THEN 'automation'
                WHEN j.message_id IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.event_mailings e
                                                           WHERE e.org_id = _org AND e.message_id = j.message_id) THEN 'event'
                ELSE 'regular' END AS cls
      FROM ccm.usage_ledger l
      LEFT JOIN ccm.system_mails sm ON sm.mail_id = l.job_id AND sm.org_id = _org
      LEFT JOIN ccm.send_jobs j ON j.job_id = l.job_id
      LEFT JOIN ccm.messages m ON m.message_id = j.message_id
     WHERE l.org_id = _org AND l.at >= m0 AND l.at < m1 AND l.kind IN ('email_sent','email_received'))
  SELECT coalesce(sum(q) FILTER (WHERE cls = 'regular'), 0) AS reg, coalesce(sum(q) FILTER (WHERE cls = 'marketing'), 0) AS mkt,
         coalesce(sum(q) FILTER (WHERE cls = 'automation'), 0) AS aut, coalesce(sum(q) FILTER (WHERE cls = 'event'), 0) AS evt,
         coalesce(sum(q) FILTER (WHERE cls = 'other'), 0) AS oth, coalesce(sum(q) FILTER (WHERE cls = 'received'), 0) AS rcv
    INTO r FROM x;
  vals := jsonb_build_object('emails_sent_regular', r.reg, 'emails_sent_marketing', r.mkt, 'emails_system_automation', r.aut,
                             'emails_system_event', r.evt, 'emails_system_other', r.oth, 'emails_received', r.rcv);
  src := jsonb_build_object('emails_sent_regular', 'ledger', 'emails_sent_marketing', 'ledger', 'emails_system_automation', 'ledger',
                            'emails_system_event', 'ledger', 'emails_system_other', 'ledger', 'emails_received', 'ledger');

  -- KI (Zähler je Monat und Funktion; Übersetzung = Funktion translate, Tokens ein + aus)
  SELECT coalesce(sum(a.requests), 0) AS rq, coalesce(sum(a.tokens_in), 0) AS ti, coalesce(sum(a.tokens_out), 0) AS tout,
         coalesce(sum(a.tokens_in + a.tokens_out) FILTER (WHERE a.feature = 'translate'), 0) AS tr
    INTO r FROM ccm.ai_usage a WHERE a.org_id = _org AND a.month = _m;
  vals := vals || jsonb_build_object('ai_requests', r.rq, 'ai_tokens_in', r.ti, 'ai_tokens_out', r.tout, 'translation_tokens', r.tr);
  src := src || '{"ai_requests": "ai_usage", "ai_tokens_in": "ai_usage", "ai_tokens_out": "ai_usage", "translation_tokens": "ai_usage"}';
  FOR r IN SELECT a.feature, a.requests, a.tokens_in, a.tokens_out FROM ccm.ai_usage a WHERE a.org_id = _org AND a.month = _m LOOP
    n := n + ccm.ctl_put(_org, _m, 'ai_requests', r.feature, r.requests, 'ai_usage')
           + ccm.ctl_put(_org, _m, 'ai_tokens_in', r.feature, r.tokens_in, 'ai_usage')
           + ccm.ctl_put(_org, _m, 'ai_tokens_out', r.feature, r.tokens_out, 'ai_usage');
  END LOOP;

  -- Automationen, Veranstaltungen, Migration, Ereignisse, neue Anhänge
  vals := vals || jsonb_build_object(
    'automation_runs', (SELECT count(*) FROM ccm.automation_runs x WHERE x.org_id = _org AND x.enrolled_at >= m0 AND x.enrolled_at < m1),
    'event_mailings', (SELECT count(*) FROM ccm.event_mailings x WHERE x.org_id = _org AND x.status = 'queued'
                         AND coalesce(x.done_at, x.created_at) >= m0 AND coalesce(x.done_at, x.created_at) < m1),
    'migration_bytes', (SELECT coalesce(sum(x.bytes_done), 0) FROM ccm.migration_jobs x WHERE x.org_id = _org AND x.started_at IS NOT NULL
                          AND coalesce(x.finished_at, now()) >= m0 AND coalesce(x.finished_at, now()) < m1),
    'migration_messages', (SELECT coalesce(sum(x.messages_done), 0) FROM ccm.migration_jobs x WHERE x.org_id = _org AND x.started_at IS NOT NULL
                             AND coalesce(x.finished_at, now()) >= m0 AND coalesce(x.finished_at, now()) < m1),
    'tracking_events', (SELECT count(*) FROM ccm.tracking_events x WHERE x.org_id = _org AND x.at >= m0 AND x.at < m1),
    'delivery_events', (SELECT count(*) FROM ccm.delivery_events x WHERE x.org_id = _org AND x.received_at >= m0 AND x.received_at < m1),
    'attachments_added_count', (SELECT count(*) FROM ccm.attachments x WHERE x.org_id = _org AND x.created_at >= m0 AND x.created_at < m1),
    'attachments_added_bytes', (SELECT coalesce(sum(x.size), 0) FROM ccm.attachments x WHERE x.org_id = _org AND x.created_at >= m0 AND x.created_at < m1));
  src := src || '{"automation_runs": "db", "event_mailings": "db", "migration_bytes": "db", "migration_messages": "db",
                  "tracking_events": "db", "delivery_events": "db", "attachments_added_count": "db", "attachments_added_bytes": "db"}';

  -- Bestände nur im laufenden Monat (Stand jetzt)
  IF running THEN
    SELECT count(*) AS total, count(b.used_bytes) AS known, coalesce(sum(b.used_bytes), 0) AS used
      INTO r FROM ccm.mailboxes b WHERE b.org_id = _org AND b.status <> 'deleted';
    mb_src := CASE WHEN r.total = 0 THEN 'db' WHEN r.known = 0 THEN 'unavailable' WHEN r.known < r.total THEN 'partial' ELSE 'mailserver' END;
    vals := vals || jsonb_build_object(
      'members', (SELECT count(*) FROM ccm.memberships x WHERE x.org_id = _org AND x.status = 'active'),
      'contacts', (SELECT count(*) FROM ccm.contacts x WHERE x.org_id = _org),
      'mailboxes', r.total,
      'domains_sending', (SELECT count(DISTINCT x.domain) FROM ccm.sender_identities x WHERE x.org_id = _org),
      'domains_mail', (SELECT count(*) FROM ccm.mail_domains x WHERE x.org_id = _org AND x.deleted_at IS NULL),
      'attachments_count', (SELECT count(*) FROM ccm.attachments x WHERE x.org_id = _org),
      'storage_attachments_bytes', (SELECT coalesce(sum(x.size), 0) FROM ccm.attachments x WHERE x.org_id = _org),
      'media_count', (SELECT count(*) FROM ccm.media x WHERE x.org_id = _org),
      'storage_media_bytes', (SELECT coalesce(sum(x.size), 0) FROM ccm.media x WHERE x.org_id = _org),
      'storage_mailboxes_bytes', CASE WHEN mb_src = 'unavailable' THEN 0 ELSE r.used END);
    vals := vals || jsonb_build_object('storage_total_bytes', (vals->>'storage_attachments_bytes')::bigint
                                       + (vals->>'storage_media_bytes')::bigint + (vals->>'storage_mailboxes_bytes')::bigint);
    src := src || jsonb_build_object('members', 'db', 'contacts', 'db', 'mailboxes', 'db', 'domains_sending', 'db', 'domains_mail', 'db',
                                     'attachments_count', 'db', 'storage_attachments_bytes', 'db', 'media_count', 'db',
                                     'storage_media_bytes', 'db', 'storage_mailboxes_bytes', mb_src,
                                     'storage_total_bytes', CASE WHEN mb_src IN ('unavailable', 'partial') THEN 'partial' ELSE 'db' END);
  END IF;

  FOR k IN SELECT jsonb_object_keys(vals) LOOP
    n := n + ccm.ctl_put(_org, _m, k, '', (vals->>k)::bigint, src->>k);
    IF running THEN
      PERFORM ccm.ctl_put_daily(_org, today, k, (vals->>k)::bigint, k = ANY (flow), src->>k);
    END IF;
  END LOOP;

  UPDATE ccm.ctl_org_months SET
    computed_at = now(),
    plan_id = CASE WHEN running OR plan_id IS NULL THEN o.plan_id ELSE plan_id END,
    addons = CASE WHEN running THEN ARRAY(SELECT x.addon_id FROM ccm.org_addons x WHERE x.org_id = _org AND x.status = 'active'
                                           ORDER BY x.addon_id) ELSE addons END,
    org_status = CASE WHEN running THEN o.status ELSE org_status END,
    frozen = NOT running,
    frozen_at = CASE WHEN running THEN NULL ELSE now() END
   WHERE org_id = _org AND month = _m;
  RETURN n;
END $f$;

-- Offene Vormonate abschließen und laufenden Monat berechnen (ohne Drossel). Erster Lauf einer Organisation: Flussgrößen der
-- letzten 12 Monate (ab Anlage) nachrechnen und einfrieren. -> {changed, frozen_months[]}
CREATE OR REPLACE FUNCTION ccm.ctl_collect_now(_org text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cur_m date := date_trunc('month', now() AT TIME ZONE 'UTC')::date; n int := 0; pm date; fz date[] := '{}'; created date;
BEGIN
  SELECT date_trunc('month', o.created_at AT TIME ZONE 'UTC')::date INTO created FROM ccm.orgs o WHERE o.org_id = _org;
  IF created IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.ctl_org_months c WHERE c.org_id = _org) THEN
    FOR pm IN SELECT g::date FROM generate_series(greatest(created, (cur_m - interval '12 months')::date)::timestamp,
                                                  (cur_m - interval '1 month')::timestamp, interval '1 month') g LOOP
      n := n + ccm.ctl_collect_org(_org, pm);
      fz := fz || pm;
    END LOOP;
  END IF;
  FOR pm IN SELECT c.month FROM ccm.ctl_org_months c WHERE c.org_id = _org AND c.month < cur_m AND NOT c.frozen ORDER BY c.month LOOP
    n := n + ccm.ctl_collect_org(_org, pm);
    fz := fz || pm;
  END LOOP;
  n := n + ccm.ctl_collect_org(_org, cur_m);
  RETURN jsonb_build_object('changed', n, 'frozen_months', (SELECT coalesce(jsonb_agg(to_char(x, 'YYYY-MM') ORDER BY x), '[]'::jsonb)
                                                             FROM unnest(fz) x));
END $f$;

-- =====================================================================================================
-- Kosten und Umsatz
-- =====================================================================================================
-- Kosten einer Mengenart (tagesanteilig über die Preisversionen des Monats) in Mikro-Einheiten der Berichtswährung
CREATE OR REPLACE FUNCTION ccm.ctl_unit_cost(_type text, _dim text, _m date, _qty numeric, _div numeric, _rc text, _at date)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE d int := ((_m + interval '1 month')::date - _m); s record; fx numeric; tot numeric := 0; fnd boolean := false;
        miss jsonb := '[]'::jsonb; ids jsonb := '[]'::jsonb;
BEGIN
  FOR s IN SELECT p.price_id, p.currency, p.unit_price_micros, g.days
             FROM ccm.ctl_segments((SELECT array_agg(x.price_id ORDER BY x.price_id) FROM ccm.cost_prices x
                                     WHERE x.cost_type = _type AND x.dimension = _dim),
                                   (SELECT array_agg(x.valid_from ORDER BY x.price_id) FROM ccm.cost_prices x
                                     WHERE x.cost_type = _type AND x.dimension = _dim), _m) g
             JOIN ccm.cost_prices p ON p.price_id = g.id LOOP
    fnd := true;
    ids := ids || to_jsonb(s.price_id);
    fx := ccm.ctl_fx(s.currency, _rc, _at);
    IF fx IS NULL THEN miss := miss || to_jsonb(s.currency); CONTINUE; END IF;
    tot := tot + coalesce(_qty, 0) * s.days * s.unit_price_micros * fx / (d * _div);
  END LOOP;
  RETURN jsonb_build_object('found', fnd, 'micros', tot, 'fx_missing', miss, 'price_ids', ids);
END $f$;

-- Kostenzeile je Organisation; ohne Preis der Art wird (falls angegeben) die Ersatzart verwendet (z. B. Marketing → regulär)
CREATE OR REPLACE FUNCTION ccm.ctl_cost_line(_org text, _type text, _dim text, _qty numeric, _div numeric, _m date, _rc text,
                                             _at date, _fallback text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE c jsonb := ccm.ctl_unit_cost(_type, _dim, _m, _qty, _div, _rc, _at);
BEGIN
  IF NOT (c->>'found')::boolean AND _dim <> '' THEN c := ccm.ctl_unit_cost(_type, '', _m, _qty, _div, _rc, _at); END IF;
  IF NOT (c->>'found')::boolean AND _fallback IS NOT NULL THEN c := ccm.ctl_unit_cost(_fallback, '', _m, _qty, _div, _rc, _at); END IF;
  RETURN jsonb_build_object('org_id', _org, 'cost_type', _type, 'dimension', _dim, 'quantity', _qty,
                            'est', (c->>'micros')::numeric, 'act', NULL,
                            'price_missing', coalesce(_qty, 0) > 0 AND NOT (c->>'found')::boolean, 'fx_missing', c->'fx_missing');
END $f$;

-- Verkaufspreise (Tarif/Zusatzpaket) einer Währung
CREATE OR REPLACE FUNCTION ccm.ctl_sale_prices(_kind text, _ref text, _cur text)
RETURNS TABLE(price_id bigint, region text, billing_interval text, amount_minor bigint, valid_from date, released boolean)
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT p.price_id, p.region, p.billing_interval, p.amount_minor, p.valid_from, p.released_at IS NOT NULL
    FROM ccm.plan_prices p WHERE _kind = 'plan' AND p.plan_id = _ref AND p.currency = _cur
  UNION ALL
  SELECT a.price_id, a.region, a.billing_interval, a.amount_minor, a.valid_from, a.released_at IS NOT NULL
    FROM ccm.addon_prices a WHERE _kind = 'addon' AND a.addon_id = _ref AND a.currency = _cur $f$;

-- Preisspur: Region der Organisation, sonst '*'; Monatspreis vor Jahrespreis
CREATE OR REPLACE FUNCTION ccm.ctl_sale_track(_kind text, _ref text, _cur text, _region text, OUT region text, OUT billing_interval text)
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
BEGIN
  region := CASE WHEN EXISTS (SELECT 1 FROM ccm.ctl_sale_prices(_kind, _ref, _cur) s WHERE s.region = _region) THEN _region ELSE '*' END;
  billing_interval := CASE WHEN EXISTS (SELECT 1 FROM ccm.ctl_sale_prices(_kind, _ref, _cur) s
                                         WHERE s.region = ctl_sale_track.region AND s.billing_interval = 'month') THEN 'month' ELSE 'year' END;
END $f$;

-- Umsatz aus Preisversionen eines Tarifs/Zusatzpakets im Monat (tagesanteilig), Mikro-Einheiten der Berichtswährung
CREATE OR REPLACE FUNCTION ccm.ctl_sale_revenue(_kind text, _ref text, _m date, _cur text, _region text, _rc text, _at date)
RETURNS jsonb LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE d int := ((_m + interval '1 month')::date - _m); t record; s record; fx numeric := ccm.ctl_fx(_cur, _rc, _at);
        tot numeric := 0; fnd boolean := false; rel boolean := true; ids jsonb := '[]'::jsonb;
BEGIN
  t := ccm.ctl_sale_track(_kind, _ref, _cur, _region);
  FOR s IN SELECT x.price_id, x.amount_minor, x.released, g.days
             FROM ccm.ctl_segments((SELECT array_agg(y.price_id ORDER BY y.price_id) FROM ccm.ctl_sale_prices(_kind, _ref, _cur) y
                                     WHERE y.region = t.region AND y.billing_interval = t.billing_interval),
                                   (SELECT array_agg(y.valid_from ORDER BY y.price_id) FROM ccm.ctl_sale_prices(_kind, _ref, _cur) y
                                     WHERE y.region = t.region AND y.billing_interval = t.billing_interval), _m) g
             JOIN ccm.ctl_sale_prices(_kind, _ref, _cur) x ON x.price_id = g.id LOOP
    fnd := true;
    rel := rel AND s.released;
    ids := ids || to_jsonb(s.price_id);
    IF fx IS NOT NULL THEN
      tot := tot + ccm.ctl_monthly_micros(s.amount_minor, t.billing_interval, _cur) * s.days * fx / d;
    END IF;
  END LOOP;
  RETURN jsonb_build_object('found', fnd, 'released', fnd AND rel, 'micros', tot, 'price_ids', ids,
                            'fx_missing', CASE WHEN fnd AND fx IS NULL THEN jsonb_build_array(_cur) ELSE '[]'::jsonb END);
END $f$;

-- Monatsumsatz einer Organisation: Vereinbarung (solange aktiv), sonst Tarifpreis; Zusatzpakete zusätzlich.
-- status: released (alle verwendeten Preise freigegeben), calculated (kalkulatorisch: mindestens einer nicht freigegeben), none
CREATE OR REPLACE FUNCTION ccm.ctl_revenue(_org text, _m date, _plan text, _addons text[], _rc text, _at date) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE d int := ((_m + interval '1 month')::date - _m); prof ccm.ctl_org_pricing; cur text; reg text; s record; fx numeric;
        tot numeric := 0; covered int := 0; anyp boolean := false; allrel boolean := true; srcs text[] := '{}';
        miss jsonb := '[]'::jsonb; r jsonb; ad text;
BEGIN
  SELECT * INTO prof FROM ccm.ctl_org_pricing WHERE org_id = _org;
  cur := coalesce(prof.currency, _rc);
  reg := coalesce(prof.region, '*');
  FOR s IN SELECT x.*, g.days
             FROM ccm.ctl_segments((SELECT array_agg(y.agreement_id ORDER BY y.agreement_id) FROM ccm.org_price_agreements y WHERE y.org_id = _org),
                                   (SELECT array_agg(y.valid_from ORDER BY y.agreement_id) FROM ccm.org_price_agreements y WHERE y.org_id = _org), _m) g
             JOIN ccm.org_price_agreements x ON x.agreement_id = g.id LOOP
    CONTINUE WHEN NOT s.active;
    covered := covered + s.days;
    anyp := true;
    allrel := allrel AND s.released_at IS NOT NULL;
    IF NOT 'agreement' = ANY (srcs) THEN srcs := srcs || 'agreement'::text; END IF;
    fx := ccm.ctl_fx(s.currency, _rc, _at);
    IF fx IS NULL THEN miss := miss || to_jsonb(s.currency); CONTINUE; END IF;
    tot := tot + ccm.ctl_monthly_micros(s.amount_minor, s.billing_interval, s.currency) * s.days * fx / d;
  END LOOP;
  IF covered < d AND _plan IS NOT NULL THEN
    r := ccm.ctl_sale_revenue('plan', _plan, _m, cur, reg, _rc, _at);
    IF (r->>'found')::boolean THEN
      anyp := true;
      allrel := allrel AND (r->>'released')::boolean;
      srcs := srcs || 'plan'::text;
      tot := tot + (r->>'micros')::numeric * (d - covered) / d;
    END IF;
    miss := miss || (r->'fx_missing');
  END IF;
  FOREACH ad IN ARRAY coalesce(_addons, '{}'::text[]) LOOP
    r := ccm.ctl_sale_revenue('addon', ad, _m, cur, reg, _rc, _at);
    IF (r->>'found')::boolean THEN
      anyp := true;
      allrel := allrel AND (r->>'released')::boolean;
      IF NOT 'addon' = ANY (srcs) THEN srcs := srcs || 'addon'::text; END IF;
      tot := tot + (r->>'micros')::numeric;
    END IF;
    miss := miss || (r->'fx_missing');
  END LOOP;
  RETURN jsonb_build_object('micros', tot, 'status', CASE WHEN NOT anyp THEN 'none' WHEN allrel THEN 'released' ELSE 'calculated' END,
                            'sources', to_jsonb(srcs), 'currency', cur, 'region', reg, 'fx_missing', miss);
END $f$;

-- Zahlungsabwicklung: Prozentsatz vom Umsatz + Fixbetrag je Zahlung (eine Zahlung je Monat, nur bei Umsatz > 0), tagesanteilig
CREATE OR REPLACE FUNCTION ccm.ctl_payment_cost(_rev numeric, _m date, _rc text, _at date) RETURNS jsonb
LANGUAGE plpgsql STABLE SET search_path = '' AS $f$
DECLARE d int := ((_m + interval '1 month')::date - _m); s record; fx numeric; tot numeric := 0; fnd boolean := false; miss jsonb := '[]'::jsonb;
BEGIN
  IF coalesce(_rev, 0) <= 0 THEN RETURN jsonb_build_object('found', false, 'micros', 0, 'fx_missing', miss); END IF;
  FOR s IN SELECT p.currency, p.unit_price_micros, p.percent_bp, g.days
             FROM ccm.ctl_segments((SELECT array_agg(x.price_id ORDER BY x.price_id) FROM ccm.cost_prices x WHERE x.cost_type = 'payment' AND x.dimension = ''),
                                   (SELECT array_agg(x.valid_from ORDER BY x.price_id) FROM ccm.cost_prices x WHERE x.cost_type = 'payment' AND x.dimension = ''), _m) g
             JOIN ccm.cost_prices p ON p.price_id = g.id LOOP
    fnd := true;
    tot := tot + _rev * s.percent_bp * s.days / (10000::numeric * d);
    fx := ccm.ctl_fx(s.currency, _rc, _at);
    IF fx IS NULL THEN miss := miss || to_jsonb(s.currency); CONTINUE; END IF;
    tot := tot + s.unit_price_micros * fx * s.days / d;
  END LOOP;
  RETURN jsonb_build_object('found', fnd, 'micros', tot, 'fx_missing', miss);
END $f$;

-- Anteil einer Organisation an einem Verteilschlüssel (equal, storage, sending); ohne Bezugsgröße gleichmäßig
CREATE OR REPLACE FUNCTION ccm.ctl_weight(_alloc text, _n int, _st numeric, _st_tot numeric, _snd numeric, _snd_tot numeric) RETURNS numeric
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE WHEN _n <= 0 THEN 0
              WHEN _alloc = 'storage' AND _st_tot > 0 THEN _st / _st_tot
              WHEN _alloc = 'sending' AND _snd_tot > 0 THEN _snd / _snd_tot
              ELSE 1::numeric / _n END $f$;

-- Kosten- und Ergebnisrechnung des Monats _m (alle Organisationen mit erfasstem Monat; _org filtert die Ausgabe).
CREATE OR REPLACE FUNCTION ccm.ctl_pnl(_m date, _org text DEFAULT NULL) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE rc text := coalesce(ccm.ctl_cfg('report_currency') #>> '{}', 'EUR');
        rexp int := ccm.ctl_exp(rc);
        scale numeric := power(10::numeric, 6 - ccm.ctl_exp(rc));
        m_end date := (_m + interval '1 month')::date - 1;
        today date := (now() AT TIME ZONE 'UTC')::date;
        at_ date := least(m_end, (now() AT TIME ZONE 'UTC')::date);
        d int := ((_m + interval '1 month')::date - _m);
        mdl text := coalesce(ccm.ctl_cfg('ai_default_model') #>> '{}', '');
        o record; s record; f record; v record; rev jsonb; ln jsonb; pc jsonb;
        lines jsonb := '[]'::jsonb; revs jsonb := '[]'::jsonb; ow jsonb := '{}'::jsonb; warns jsonb := '[]'::jsonb;
        n int := 0; st_tot numeric := 0; snd_tot numeric := 0; amt numeric; fx numeric; w numeric; k text;
        un_est numeric := 0; un_act numeric := 0; model text; has_tr boolean; ai_dim_in text; ai_dim_out text; out jsonb;
BEGIN
  FOR o IN SELECT c.org_id, c.plan_id, c.addons, g.display_name,
                  ccm.ctl_qty(c.org_id, _m, 'storage_total_bytes') AS st,
                  ccm.ctl_qty(c.org_id, _m, 'emails_sent_regular') AS reg,
                  ccm.ctl_qty(c.org_id, _m, 'emails_sent_marketing') AS mkt,
                  ccm.ctl_qty(c.org_id, _m, 'emails_system_automation') + ccm.ctl_qty(c.org_id, _m, 'emails_system_event')
                    + ccm.ctl_qty(c.org_id, _m, 'emails_system_other') AS sys,
                  ccm.ctl_qty(c.org_id, _m, 'emails_received') AS rcv,
                  ccm.ctl_qty(c.org_id, _m, 'domains_sending') + ccm.ctl_qty(c.org_id, _m, 'domains_mail') AS dom,
                  ccm.ctl_qty(c.org_id, _m, 'mailboxes') AS mbx,
                  ccm.ctl_qty(c.org_id, _m, 'ai_tokens_in') AS ai_in, ccm.ctl_qty(c.org_id, _m, 'ai_tokens_out') AS ai_out,
                  ccm.ctl_qty(c.org_id, _m, 'ai_tokens_in', 'translate') AS tr_in, ccm.ctl_qty(c.org_id, _m, 'ai_tokens_out', 'translate') AS tr_out,
                  (SELECT a.model FROM ccm.ai_settings a WHERE a.org_id = c.org_id) AS ai_model
             FROM ccm.ctl_org_months c JOIN ccm.orgs g ON g.org_id = c.org_id
            WHERE c.month = _m ORDER BY c.org_id LOOP
    n := n + 1;
    st_tot := st_tot + o.st;
    snd_tot := snd_tot + o.reg + o.mkt + o.sys;
    ow := ow || jsonb_build_object(o.org_id, jsonb_build_object('st', o.st, 'snd', o.reg + o.mkt + o.sys));
    rev := ccm.ctl_revenue(o.org_id, _m, o.plan_id, o.addons, rc, at_);
    revs := revs || jsonb_build_object('org_id', o.org_id, 'plan_id', o.plan_id, 'display_name', o.display_name,
                                       'micros', rev->'micros', 'status', rev->'status', 'sources', rev->'sources');
    warns := warns || (SELECT coalesce(jsonb_agg(jsonb_build_object('code', 'fx_missing', 'currency', x)), '[]'::jsonb)
                         FROM jsonb_array_elements_text(rev->'fx_missing') x);
    -- Mengenkosten
    model := coalesce(o.ai_model, mdl);
    has_tr := EXISTS (SELECT 1 FROM ccm.cost_prices x WHERE x.cost_type = 'translation_tokens_1m' AND x.valid_from <= m_end);
    FOREACH ln IN ARRAY ARRAY[
        ccm.ctl_cost_line(o.org_id, 'storage_gb_month', '', o.st, 1000000000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'mail_regular_1000', '', o.reg, 1000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'mail_marketing_1000', '', o.mkt, 1000, _m, rc, at_, 'mail_regular_1000'),
        ccm.ctl_cost_line(o.org_id, 'mail_system_1000', '', o.sys, 1000, _m, rc, at_, 'mail_regular_1000'),
        ccm.ctl_cost_line(o.org_id, 'mail_received_1000', '', o.rcv, 1000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'ai_tokens_in_1m', model, o.ai_in - CASE WHEN has_tr THEN o.tr_in ELSE 0 END, 1000000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'ai_tokens_out_1m', model, o.ai_out - CASE WHEN has_tr THEN o.tr_out ELSE 0 END, 1000000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'translation_tokens_1m', '', CASE WHEN has_tr THEN o.tr_in + o.tr_out ELSE 0 END, 1000000, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'domain_month', '', o.dom, 1, _m, rc, at_),
        ccm.ctl_cost_line(o.org_id, 'mailbox_month', '', o.mbx, 1, _m, rc, at_)] LOOP
      IF (ln->>'price_missing')::boolean THEN
        warns := warns || jsonb_build_object('code', 'price_missing', 'cost_type', ln->>'cost_type');
      END IF;
      warns := warns || (SELECT coalesce(jsonb_agg(jsonb_build_object('code', 'fx_missing', 'currency', x)), '[]'::jsonb)
                           FROM jsonb_array_elements_text(ln->'fx_missing') x);
      IF (ln->>'quantity')::numeric > 0 OR (ln->>'est')::numeric > 0 THEN
        lines := lines || (ln - 'price_missing' - 'fx_missing');
      END IF;
    END LOOP;
    pc := ccm.ctl_payment_cost((rev->>'micros')::numeric, _m, rc, at_);
    IF (pc->>'found')::boolean THEN
      lines := lines || jsonb_build_object('org_id', o.org_id, 'cost_type', 'payment', 'dimension', '', 'quantity', 1,
                                           'est', (pc->>'micros')::numeric, 'act', NULL);
    END IF;
  END LOOP;

  -- Fix- und sonstige Kosten je Version, verteilt nach Schlüssel
  FOR f IN SELECT DISTINCT x.cost_type, x.dimension FROM ccm.cost_prices x
            WHERE x.cost_type IN ('infrastructure_month','other_month') AND x.valid_from <= m_end LOOP
    FOR s IN SELECT p.*, g.days
               FROM ccm.ctl_segments((SELECT array_agg(x.price_id ORDER BY x.price_id) FROM ccm.cost_prices x
                                       WHERE x.cost_type = f.cost_type AND x.dimension = f.dimension),
                                     (SELECT array_agg(x.valid_from ORDER BY x.price_id) FROM ccm.cost_prices x
                                       WHERE x.cost_type = f.cost_type AND x.dimension = f.dimension), _m) g
               JOIN ccm.cost_prices p ON p.price_id = g.id LOOP
      fx := ccm.ctl_fx(s.currency, rc, at_);
      IF fx IS NULL THEN warns := warns || jsonb_build_object('code', 'fx_missing', 'currency', s.currency); CONTINUE; END IF;
      amt := s.unit_price_micros * fx * s.days / d;
      IF s.allocation = 'direct' THEN
        IF ow ? s.org_id THEN
          lines := lines || jsonb_build_object('org_id', s.org_id, 'cost_type', f.cost_type, 'dimension', f.dimension, 'quantity', NULL,
                                               'est', amt, 'act', NULL);
        ELSE
          un_est := un_est + amt;
        END IF;
      ELSIF n = 0 THEN
        un_est := un_est + amt;
      ELSE
        FOR k IN SELECT jsonb_object_keys(ow) LOOP
          w := ccm.ctl_weight(s.allocation, n, (ow->k->>'st')::numeric, st_tot, (ow->k->>'snd')::numeric, snd_tot);
          lines := lines || jsonb_build_object('org_id', k, 'cost_type', f.cost_type, 'dimension', f.dimension, 'quantity', NULL,
                                               'est', amt * w, 'act', NULL);
        END LOOP;
      END IF;
    END LOOP;
  END LOOP;

  -- Tatsächliche Anbieterkosten (tagesanteilig auf den Monat, verteilt nach Schlüssel)
  FOR v IN SELECT * FROM ccm.provider_invoices x WHERE x.voided_at IS NULL AND x.period_start <= m_end AND x.period_end >= _m LOOP
    fx := ccm.ctl_fx(v.currency, rc, at_);
    IF fx IS NULL THEN warns := warns || jsonb_build_object('code', 'fx_missing', 'currency', v.currency); CONTINUE; END IF;
    amt := v.amount_minor::numeric * power(10::numeric, 6 - ccm.ctl_exp(v.currency)) * fx
           * (least(v.period_end, m_end) - greatest(v.period_start, _m) + 1) / (v.period_end - v.period_start + 1);
    IF v.allocation = 'direct' THEN
      IF ow ? v.org_id THEN
        lines := lines || jsonb_build_object('org_id', v.org_id, 'cost_type', v.cost_type, 'dimension', '', 'quantity', NULL, 'est', NULL, 'act', amt);
      ELSE
        un_act := un_act + amt;
      END IF;
    ELSIF n = 0 THEN
      un_act := un_act + amt;
    ELSE
      FOR k IN SELECT jsonb_object_keys(ow) LOOP
        w := ccm.ctl_weight(v.allocation, n, (ow->k->>'st')::numeric, st_tot, (ow->k->>'snd')::numeric, snd_tot);
        lines := lines || jsonb_build_object('org_id', k, 'cost_type', v.cost_type, 'dimension', '', 'quantity', NULL, 'est', NULL, 'act', amt * w);
      END LOOP;
    END IF;
  END LOOP;

  -- Zusammenfassen: je Zeile (Organisation, Kostenart, Dimension) runden; Summen aus gerundeten Zeilen
  WITH l AS (SELECT * FROM jsonb_to_recordset(lines) AS x(org_id text, cost_type text, dimension text, quantity numeric, est numeric, act numeric)),
  g AS (SELECT l.org_id, l.cost_type, coalesce(l.dimension, '') AS dimension, max(l.quantity) AS quantity,
               round(coalesce(sum(l.est), 0) / scale)::bigint AS est_minor, round(coalesce(sum(l.act), 0) / scale)::bigint AS act_minor,
               bool_or(l.act IS NOT NULL) AS has_act
          FROM l WHERE _org IS NULL OR l.org_id = _org GROUP BY 1, 2, 3),
  r AS (SELECT * FROM jsonb_to_recordset(revs) AS x(org_id text, plan_id text, display_name text, micros numeric, status text, sources jsonb)),
  po AS (SELECT r.org_id, r.plan_id, r.display_name, r.status, r.sources, round(r.micros / scale)::bigint AS rev,
                coalesce((SELECT sum(g.est_minor) FROM g WHERE g.org_id = r.org_id), 0)::bigint AS est,
                coalesce((SELECT sum(g.act_minor) FROM g WHERE g.org_id = r.org_id AND g.has_act), 0)::bigint AS act,
                coalesce((SELECT bool_or(g.has_act) FROM g WHERE g.org_id = r.org_id), false) AS has_act,
                coalesce((SELECT jsonb_agg(jsonb_build_object('cost_type', g.cost_type, 'dimension', g.dimension, 'quantity', g.quantity,
                                                              'estimated_minor', g.est_minor,
                                                              'actual_minor', CASE WHEN g.has_act THEN g.act_minor END)
                                           ORDER BY g.cost_type, g.dimension) FROM g WHERE g.org_id = r.org_id), '[]'::jsonb) AS costs
           FROM r WHERE _org IS NULL OR r.org_id = _org),
  ct AS (SELECT g.cost_type, sum(g.est_minor)::bigint AS est, sum(g.act_minor) FILTER (WHERE g.has_act)::bigint AS act FROM g GROUP BY 1)
  SELECT jsonb_build_object(
    'month', to_char(_m, 'YYYY-MM'), 'report_currency', rc, 'minor_units', rexp,
    'running', _m = date_trunc('month', today::timestamp)::date,
    'all_frozen', NOT EXISTS (SELECT 1 FROM ccm.ctl_org_months c WHERE c.month = _m AND NOT c.frozen),
    'fx_date', at_, 'days', d, 'generated_at', now(),
    'orgs', coalesce((SELECT jsonb_agg(jsonb_build_object(
        'org_id', po.org_id, 'display_name', po.display_name, 'plan_id', po.plan_id,
        'revenue_minor', po.rev, 'revenue_status', po.status, 'revenue_sources', po.sources,
        'estimated_cost_minor', po.est, 'contribution_minor', po.rev - po.est,
        'margin_bp', CASE WHEN po.rev > 0 THEN round((po.rev - po.est) * 10000.0 / po.rev)::int END,
        'actual_cost_minor', CASE WHEN po.has_act THEN po.act END,
        'actual_contribution_minor', CASE WHEN po.has_act THEN po.rev - po.act END,
        'deviation_minor', CASE WHEN po.has_act THEN po.act - po.est END,
        'deviation_bp', CASE WHEN po.has_act AND po.est > 0 THEN round((po.act - po.est) * 10000.0 / po.est)::int END,
        'costs', po.costs) ORDER BY po.org_id) FROM po), '[]'::jsonb),
    'plans', coalesce((SELECT jsonb_agg(jsonb_build_object(
        'plan_id', x.plan_id, 'orgs', x.orgs, 'revenue_minor', x.rev, 'estimated_cost_minor', x.est, 'contribution_minor', x.rev - x.est,
        'margin_bp', CASE WHEN x.rev > 0 THEN round((x.rev - x.est) * 10000.0 / x.rev)::int END,
        'actual_cost_minor', x.act, 'calculated', x.calc) ORDER BY x.plan_id)
        FROM (SELECT po.plan_id, count(*)::int AS orgs, sum(po.rev)::bigint AS rev, sum(po.est)::bigint AS est,
                     sum(po.act) FILTER (WHERE po.has_act)::bigint AS act, bool_or(po.status = 'calculated') AS calc
                FROM po GROUP BY po.plan_id) x), '[]'::jsonb),
    'cost_types', coalesce((SELECT jsonb_agg(jsonb_build_object('cost_type', ct.cost_type, 'estimated_minor', ct.est, 'actual_minor', ct.act,
                                                                'deviation_minor', CASE WHEN ct.act IS NOT NULL THEN ct.act - ct.est END)
                                             ORDER BY ct.cost_type) FROM ct), '[]'::jsonb),
    'totals', (SELECT jsonb_build_object('orgs', count(*), 'revenue_minor', coalesce(sum(po.rev), 0), 'estimated_cost_minor', coalesce(sum(po.est), 0),
                                         'contribution_minor', coalesce(sum(po.rev - po.est), 0),
                                         'margin_bp', CASE WHEN sum(po.rev) > 0 THEN round(sum(po.rev - po.est) * 10000.0 / sum(po.rev))::int END,
                                         'actual_cost_minor', sum(po.act) FILTER (WHERE po.has_act),
                                         'calculated', coalesce(bool_or(po.status = 'calculated'), false)) FROM po),
    'unallocated', jsonb_build_object('estimated_minor', CASE WHEN _org IS NULL THEN round(un_est / scale)::bigint ELSE 0 END,
                                      'actual_minor', CASE WHEN _org IS NULL THEN round(un_act / scale)::bigint ELSE 0 END),
    'warnings', (SELECT coalesce(jsonb_agg(DISTINCT x), '[]'::jsonb) FROM jsonb_array_elements(warns) x))
    INTO out;
  RETURN out;
END $f$;

-- =====================================================================================================
-- Warnungen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ctl_alert_raise(_org text, _kind text, _metric text, _period text, _details jsonb) RETURNS int
LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.ctl_alerts a WHERE a.org_id = _org AND a.kind = _kind AND a.metric = _metric
                                              AND a.period = _period AND a.status = 'closed') THEN
    RETURN 0;          -- vom Betreiber für diesen Zeitraum geschlossen
  END IF;
  UPDATE ccm.ctl_alerts SET last_seen = now(), count = count + 1, details = _details
   WHERE org_id = _org AND kind = _kind AND metric = _metric AND status <> 'closed';
  IF FOUND THEN RETURN 0; END IF;
  INSERT INTO ccm.ctl_alerts(org_id, kind, metric, period, details) VALUES (_org, _kind, _metric, _period, _details) ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n > 0 THEN PERFORM ccm.ops_event('controlling', 'alert_' || _kind, _org, 'warn'); END IF;
  RETURN n;
END $f$;

-- Prüft Kontingente und Anstiege (Tag _day) sowie – wenn _pnl_month gesetzt – die Wirtschaftlichkeit dieses Monats.
-- Keine Sperren, nur Warnungen. -> Zahl neu angelegter Warnungen
CREATE OR REPLACE FUNCTION ccm.ctl_alerts_eval(_org text, _day date, _pnl_month date DEFAULT NULL) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := 0; qc jsonb := ccm.ctl_cfg('threshold_quota'); inc jsonb := ccm.ctl_cfg('threshold_increase');
        un jsonb := ccm.ctl_cfg('threshold_unprofitable'); warn int; p ccm.plans; k text; cap bigint; used bigint;
        m date := date_trunc('month', _day::timestamp)::date; av numeric; cnt int; fac bigint; wd int; wm int; mq bigint; po jsonb;
        rev bigint; contrib bigint; mbp int;
BEGIN
  SELECT pl.* INTO p FROM ccm.orgs o JOIN ccm.plans pl ON pl.plan_id = o.plan_id WHERE o.org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;

  -- Kontingente (wie ccm.quota_check bzw. ccm.limits_of)
  warn := coalesce(ccm.ctl_int(qc->'warn_bp', 1, 10000), 8000);
  FOR k, cap, used IN
      SELECT 'members'::text, p.max_members::bigint,
             (SELECT count(*) FROM ccm.memberships x WHERE x.org_id = _org AND x.status = 'active')
           + (SELECT count(*) FROM ccm.invitations i WHERE i.org_id = _org AND i.status = 'pending' AND i.expires_at > now())
      UNION ALL SELECT 'contacts', p.max_contacts::bigint, (SELECT count(*) FROM ccm.contacts x WHERE x.org_id = _org)
      UNION ALL SELECT 'storage_bytes', p.storage_bytes, (SELECT coalesce(sum(a.size), 0)::bigint FROM ccm.attachments a WHERE a.org_id = _org)
      UNION ALL SELECT 'emails_month', l.monthly_cap::bigint, l.used_month::bigint FROM ccm.limits_of(_org) l LOOP
    IF cap IS NOT NULL AND ((cap = 0 AND used > 0) OR (cap > 0 AND used * 10000 >= cap * warn)) THEN
      n := n + ccm.ctl_alert_raise(_org, 'quota', k, to_char(m, 'YYYY-MM'),
             jsonb_build_object('used', used, 'limit', cap, 'ratio_bp', CASE WHEN cap > 0 THEN (used * 10000 / cap) END,
                                'warn_bp', warn, 'exhausted', used >= cap));
    END IF;
  END LOOP;

  -- Ungewöhnlicher Anstieg: Tageswert gegenüber Mittel der Vortage, Monatswert gegenüber Mittel der Vormonate
  fac := coalesce(ccm.ctl_int(inc->'factor_bp', 10001, 10000000), 30000);
  wd := coalesce(ccm.ctl_int(inc->'window_days', 1, 90), 7);
  wm := coalesce(ccm.ctl_int(inc->'window_months', 1, 24), 3);
  mq := coalesce(ccm.ctl_int(inc->'min_quantity', 0, 1000000000000000), 100);
  FOR k IN SELECT jsonb_array_elements_text(CASE WHEN jsonb_typeof(inc->'metrics') = 'array' THEN inc->'metrics' ELSE '[]'::jsonb END) LOOP
    SELECT d.quantity INTO used FROM ccm.usage_daily d WHERE d.org_id = _org AND d.day = _day AND d.metric = k AND d.dimension = '';
    IF used IS NOT NULL AND used >= mq
       AND EXISTS (SELECT 1 FROM ccm.usage_daily d WHERE d.org_id = _org AND d.day = _day - 1 AND d.metric = k AND d.dimension = '') THEN
      SELECT avg(d.quantity), count(*) INTO av, cnt FROM ccm.usage_daily d
       WHERE d.org_id = _org AND d.metric = k AND d.dimension = '' AND d.day >= _day - wd AND d.day < _day;
      IF cnt >= least(3, wd) AND used * 10000 > coalesce(av, 0) * fac THEN
        n := n + ccm.ctl_alert_raise(_org, 'increase', k, to_char(_day, 'YYYY-MM-DD'),
               jsonb_build_object('scope', 'day', 'value', used, 'average', round(coalesce(av, 0), 2), 'factor_bp', fac,
                                  'window', wd, 'samples', cnt));
      END IF;
    END IF;
    SELECT u.quantity INTO used FROM ccm.usage_monthly u WHERE u.org_id = _org AND u.month = m AND u.metric = k AND u.dimension = '';
    IF used IS NOT NULL AND used >= mq THEN
      SELECT avg(u.quantity), count(*) INTO av, cnt FROM ccm.usage_monthly u
       WHERE u.org_id = _org AND u.metric = k AND u.dimension = '' AND u.month >= (m - make_interval(months => wm))::date AND u.month < m;
      IF cnt >= 1 AND used * 10000 > coalesce(av, 0) * fac THEN
        n := n + ccm.ctl_alert_raise(_org, 'increase', k || '@month', to_char(m, 'YYYY-MM'),
               jsonb_build_object('scope', 'month', 'value', used, 'average', round(coalesce(av, 0), 2), 'factor_bp', fac,
                                  'window', wm, 'samples', cnt));
      END IF;
    END IF;
  END LOOP;

  -- Wirtschaftlichkeit (abgeschlossener Monat)
  IF _pnl_month IS NOT NULL THEN
    SELECT x INTO po FROM jsonb_array_elements(ccm.ctl_pnl(_pnl_month, _org)->'orgs') x WHERE x->>'org_id' = _org;
    IF po IS NOT NULL THEN
      rev := (po->>'revenue_minor')::bigint;
      contrib := (po->>'contribution_minor')::bigint;
      mbp := (po->>'margin_bp')::int;
      IF (rev > 0 OR coalesce((un->>'include_zero_revenue')::boolean, true))
         AND (contrib < coalesce(ccm.ctl_int(un->'min_contribution_minor', -1000000000000000, 1000000000000000), 0)
              OR (ccm.ctl_int(un->'min_margin_bp', -1000000, 10000) IS NOT NULL AND rev > 0
                  AND mbp < ccm.ctl_int(un->'min_margin_bp', -1000000, 10000))) THEN
        n := n + ccm.ctl_alert_raise(_org, 'unprofitable', '', to_char(_pnl_month, 'YYYY-MM'),
               jsonb_build_object('revenue_minor', rev, 'estimated_cost_minor', (po->>'estimated_cost_minor')::bigint,
                                  'contribution_minor', contrib, 'margin_bp', mbp, 'revenue_status', po->>'revenue_status',
                                  'currency', coalesce(ccm.ctl_cfg('report_currency') #>> '{}', 'EUR')));
      END IF;
    END IF;
  END IF;
  RETURN n;
END $f$;

-- Worker: je Organisation höchstens einmal je Stunde (laufender Monat), Vormonate abschließen, Warnungen. -> Zahl geänderter Zeilen
CREATE OR REPLACE FUNCTION ccm.ctl_collect_due(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cur_m date := date_trunc('month', now() AT TIME ZONE 'UTC')::date; r record; res jsonb; n int := 0; pm text;
BEGIN
  FOR r IN SELECT o.org_id FROM ccm.orgs o LEFT JOIN ccm.ctl_org_months c ON c.org_id = o.org_id AND c.month = cur_m
            WHERE o.status <> 'ended' AND (c.computed_at IS NULL OR c.computed_at < now() - interval '1 hour')
            ORDER BY c.computed_at NULLS FIRST, o.org_id LIMIT least(greatest(coalesce(_limit, 20), 1), 100000) LOOP
    BEGIN
      res := ccm.ctl_collect_now(r.org_id);
      n := n + (res->>'changed')::int;
      PERFORM ccm.ctl_alerts_eval(r.org_id, (now() AT TIME ZONE 'UTC')::date, NULL);
      FOR pm IN SELECT jsonb_array_elements_text(res->'frozen_months') LOOP
        PERFORM ccm.ctl_alerts_eval(r.org_id, (now() AT TIME ZONE 'UTC')::date, ccm.ctl_month(pm));
      END LOOP;
    EXCEPTION WHEN others THEN
      PERFORM ccm.ops_event('controlling', 'collect_failed', r.org_id, 'error');
    END;
  END LOOP;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Mandant: freigegebener Preis der eigenen Organisation (sonst NULL). Gilt nur, wenn die heute wirksame Version freigegeben ist.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.org_plan_price(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE today date := (now() AT TIME ZONE 'UTC')::date; a ccm.org_price_agreements; prof ccm.ctl_org_pricing; cur text; t record;
        s record; plan text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.org_price_agreements x WHERE x.org_id = _org AND x.valid_from <= today
   ORDER BY x.valid_from DESC, x.agreement_id DESC LIMIT 1;
  IF FOUND AND a.active THEN
    IF a.released_at IS NULL THEN RETURN NULL; END IF;
    RETURN jsonb_build_object('source', 'agreement', 'amount_minor', a.amount_minor, 'currency', a.currency,
                              'minor_units', ccm.ctl_exp(a.currency), 'billing_interval', a.billing_interval, 'valid_from', a.valid_from);
  END IF;
  SELECT o.plan_id INTO plan FROM ccm.orgs o WHERE o.org_id = _org;
  SELECT * INTO prof FROM ccm.ctl_org_pricing WHERE org_id = _org;
  cur := coalesce(prof.currency, ccm.ctl_cfg('report_currency') #>> '{}', 'EUR');
  t := ccm.ctl_sale_track('plan', plan, cur, coalesce(prof.region, '*'));
  SELECT * INTO s FROM ccm.ctl_sale_prices('plan', plan, cur) x
   WHERE x.region = t.region AND x.billing_interval = t.billing_interval AND x.valid_from <= today
   ORDER BY x.valid_from DESC, x.price_id DESC LIMIT 1;
  IF NOT FOUND OR NOT s.released THEN RETURN NULL; END IF;
  RETURN jsonb_build_object('source', 'plan', 'amount_minor', s.amount_minor, 'currency', cur, 'minor_units', ccm.ctl_exp(cur),
                            'billing_interval', t.billing_interval, 'valid_from', s.valid_from);
END $f$;

-- =====================================================================================================
-- Betreiber: Lesen (Verbrauch: alle Betreiberrollen; Kosten/Umsatz/Preise/Rechnungen: nur operator_admin)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ctl_usage_row(_org text, _m date) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'org_id', c.org_id, 'display_name', g.display_name, 'plan_id', c.plan_id, 'month', to_char(c.month, 'YYYY-MM'),
    'frozen', c.frozen, 'computed_at', c.computed_at,
    'metrics', coalesce((SELECT jsonb_object_agg(u.metric, jsonb_build_object('quantity', u.quantity, 'source', u.source))
                           FROM ccm.usage_monthly u WHERE u.org_id = c.org_id AND u.month = c.month AND u.dimension = ''), '{}'::jsonb),
    'ai_features', coalesce((SELECT jsonb_object_agg(f.dimension, jsonb_build_object(
                               'requests', ccm.ctl_qty(c.org_id, c.month, 'ai_requests', f.dimension),
                               'tokens_in', ccm.ctl_qty(c.org_id, c.month, 'ai_tokens_in', f.dimension),
                               'tokens_out', ccm.ctl_qty(c.org_id, c.month, 'ai_tokens_out', f.dimension)))
                               FROM (SELECT DISTINCT u.dimension FROM ccm.usage_monthly u
                                      WHERE u.org_id = c.org_id AND u.month = c.month AND u.metric = 'ai_requests' AND u.dimension <> '') f),
                            '{}'::jsonb))
    FROM ccm.ctl_org_months c JOIN ccm.orgs g ON g.org_id = c.org_id WHERE c.org_id = _org AND c.month = _m $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_alert_json(_a ccm.ctl_alerts, _money boolean) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('alert_id', _a.alert_id, 'org_id', _a.org_id,
                            'display_name', (SELECT o.display_name FROM ccm.orgs o WHERE o.org_id = _a.org_id),
                            'kind', _a.kind, 'metric', _a.metric, 'period', _a.period, 'status', _a.status,
                            'details', CASE WHEN _a.kind = 'unprofitable' AND NOT _money THEN '{}'::jsonb ELSE _a.details END,
                            'count', _a.count, 'first_seen', _a.first_seen, 'last_seen', _a.last_seen,
                            'acknowledged_by', _a.acknowledged_by, 'acknowledged_at', _a.acknowledged_at,
                            'closed_by', _a.closed_by, 'closed_at', _a.closed_at) $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_cost_price_json(_p ccm.cost_prices) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('price_id', _p.price_id, 'cost_type', _p.cost_type, 'dimension', _p.dimension, 'currency', _p.currency,
                            'unit_price_micros', _p.unit_price_micros, 'percent_bp', _p.percent_bp, 'allocation', _p.allocation,
                            'org_id', _p.org_id, 'label', _p.label, 'valid_from', _p.valid_from, 'created_by', _p.created_by,
                            'reason', _p.reason, 'created_at', _p.created_at,
                            'current', coalesce(_p.price_id = (SELECT x.price_id FROM ccm.cost_prices x
                                                       WHERE x.cost_type = _p.cost_type AND x.dimension = _p.dimension
                                                         AND x.valid_from <= (now() AT TIME ZONE 'UTC')::date
                                                       ORDER BY x.valid_from DESC, x.price_id DESC LIMIT 1), false)) $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_sale_json(_kind text, _id bigint) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT CASE _kind
    WHEN 'plan' THEN (SELECT jsonb_build_object('kind', 'plan', 'price_id', p.price_id, 'plan_id', p.plan_id, 'plan_version', p.plan_version,
                        'currency', p.currency, 'minor_units', ccm.ctl_exp(p.currency), 'region', p.region,
                        'billing_interval', p.billing_interval, 'amount_minor', p.amount_minor, 'valid_from', p.valid_from,
                        'released', p.released_at IS NOT NULL, 'released_at', p.released_at, 'released_by', p.released_by,
                        'created_by', p.created_by, 'reason', p.reason, 'created_at', p.created_at)
                        FROM ccm.plan_prices p WHERE p.price_id = _id)
    WHEN 'addon' THEN (SELECT jsonb_build_object('kind', 'addon', 'price_id', p.price_id, 'addon_id', p.addon_id,
                        'currency', p.currency, 'minor_units', ccm.ctl_exp(p.currency), 'region', p.region,
                        'billing_interval', p.billing_interval, 'amount_minor', p.amount_minor, 'valid_from', p.valid_from,
                        'released', p.released_at IS NOT NULL, 'released_at', p.released_at, 'released_by', p.released_by,
                        'created_by', p.created_by, 'reason', p.reason, 'created_at', p.created_at)
                        FROM ccm.addon_prices p WHERE p.price_id = _id)
    WHEN 'agreement' THEN (SELECT jsonb_build_object('kind', 'agreement', 'agreement_id', a.agreement_id, 'price_id', a.agreement_id,
                        'org_id', a.org_id, 'plan_id', a.plan_id, 'active', a.active, 'currency', a.currency,
                        'minor_units', CASE WHEN a.currency IS NOT NULL THEN ccm.ctl_exp(a.currency) END,
                        'billing_interval', a.billing_interval, 'amount_minor', a.amount_minor, 'valid_from', a.valid_from,
                        'note', a.note, 'released', a.released_at IS NOT NULL, 'released_at', a.released_at,
                        'released_by', a.released_by, 'created_by', a.created_by, 'reason', a.reason, 'created_at', a.created_at)
                        FROM ccm.org_price_agreements a WHERE a.agreement_id = _id) END $f$;

CREATE OR REPLACE FUNCTION ccm.ctl_invoice_json(_v ccm.provider_invoices) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('invoice_id', _v.invoice_id, 'provider', _v.provider, 'reference', _v.reference,
                            'period_start', _v.period_start, 'period_end', _v.period_end, 'amount_minor', _v.amount_minor,
                            'currency', _v.currency, 'minor_units', ccm.ctl_exp(_v.currency), 'cost_type', _v.cost_type,
                            'allocation', _v.allocation, 'org_id', _v.org_id, 'note', _v.note, 'created_by', _v.created_by,
                            'reason', _v.reason, 'created_at', _v.created_at, 'voided', _v.voided_at IS NOT NULL,
                            'voided_at', _v.voided_at, 'voided_by', _v.voided_by, 'void_reason', _v.void_reason) $f$;

CREATE OR REPLACE FUNCTION ccm.admin_ctl_read(_tok bytea, _kind text, _p jsonb, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, _kind NOT IN ('usage','usage_org','currencies','alerts'));
        p jsonb := coalesce(_p, '{}'::jsonb); cur_m date := date_trunc('month', now() AT TIME ZONE 'UTC')::date;
        m date; org text := nullif(p->>'org_id', ''); out jsonb; k int; st text;
BEGIN
  IF org IS NOT NULL AND NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org) THEN
    IF _kind = 'usage_org' THEN PERFORM ccm.fail('not_found'); END IF;
    PERFORM ccm.fail('invalid', '{"fields": {"org_id": "invalid"}}');
  END IF;
  IF _kind IN ('usage','report','invoices') THEN
    m := CASE WHEN p ? 'month' THEN ccm.ctl_month(p->>'month') ELSE cur_m END;
    IF m IS NULL OR m > cur_m THEN PERFORM ccm.fail('invalid', '{"fields": {"month": "invalid"}}'); END IF;
  END IF;
  CASE _kind
  WHEN 'usage' THEN
    out := jsonb_build_object('month', to_char(m, 'YYYY-MM'),
      'items', (SELECT coalesce(jsonb_agg(ccm.ctl_usage_row(c.org_id, m) ORDER BY c.org_id), '[]'::jsonb)
                  FROM ccm.ctl_org_months c WHERE c.month = m AND (org IS NULL OR c.org_id = org)));
  WHEN 'usage_org' THEN
    IF org IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
    k := coalesce(ccm.ctl_int(p->'months', 1, 24), 12);
    out := jsonb_build_object('org_id', org,
      'months', (SELECT coalesce(jsonb_agg(ccm.ctl_usage_row(org, x.month) ORDER BY x.month DESC), '[]'::jsonb)
                   FROM (SELECT c.month FROM ccm.ctl_org_months c WHERE c.org_id = org ORDER BY c.month DESC LIMIT k) x),
      'daily', (SELECT coalesce(jsonb_agg(jsonb_build_object('day', x.day, 'metrics', x.m) ORDER BY x.day DESC), '[]'::jsonb)
                  FROM (SELECT d.day, jsonb_object_agg(d.metric, d.quantity) AS m FROM ccm.usage_daily d
                         WHERE d.org_id = org AND d.day > (now() AT TIME ZONE 'UTC')::date - 31 AND d.dimension = ''
                         GROUP BY d.day) x));
  WHEN 'currencies' THEN
    out := jsonb_build_object('items', (SELECT jsonb_agg(jsonb_build_object('code', c.code, 'minor_units', c.minor_units) ORDER BY c.code)
                                          FROM ccm.ctl_currencies c),
                              'report_currency', ccm.ctl_cfg('report_currency') #>> '{}');
  WHEN 'alerts' THEN
    st := coalesce(nullif(p->>'status', ''), 'open');
    IF st NOT IN ('open','acknowledged','closed','all','active') THEN PERFORM ccm.fail('invalid', '{"fields": {"status": "invalid"}}'); END IF;
    IF p ? 'kind' AND p->>'kind' NOT IN ('unprofitable','increase','quota') THEN PERFORM ccm.fail('invalid', '{"fields": {"kind": "invalid"}}'); END IF;
    out := jsonb_build_object('items', (SELECT coalesce(jsonb_agg(ccm.ctl_alert_json(a, op.role = 'operator_admin') ORDER BY a.last_seen DESC), '[]'::jsonb)
      FROM ccm.ctl_alerts a
     WHERE a.alert_id IN (SELECT b.alert_id FROM ccm.ctl_alerts b
                           WHERE (st = 'all' OR (st = 'active' AND b.status <> 'closed') OR b.status = st)
                             AND (org IS NULL OR b.org_id = org) AND (NOT p ? 'kind' OR b.kind = p->>'kind')
                             AND (op.role = 'operator_admin' OR b.kind <> 'unprofitable')
                           ORDER BY b.last_seen DESC LIMIT 500)));
  WHEN 'report' THEN
    out := ccm.ctl_pnl(m, org);
  WHEN 'cost_prices' THEN
    IF p ? 'cost_type' AND NOT EXISTS (SELECT 1 FROM ccm.cost_prices x WHERE x.cost_type = p->>'cost_type')
       AND p->>'cost_type' NOT IN ('storage_gb_month','mail_regular_1000','mail_marketing_1000','mail_system_1000','mail_received_1000',
                                  'ai_tokens_in_1m','ai_tokens_out_1m','translation_tokens_1m','domain_month','mailbox_month',
                                  'payment','infrastructure_month','other_month') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"cost_type": "invalid"}}');
    END IF;
    out := jsonb_build_object('items', (SELECT coalesce(jsonb_agg(ccm.ctl_cost_price_json(x) ORDER BY x.cost_type, x.dimension, x.valid_from DESC, x.price_id DESC), '[]'::jsonb)
                                          FROM ccm.cost_prices x WHERE NOT p ? 'cost_type' OR x.cost_type = p->>'cost_type'));
  WHEN 'fx_rates' THEN
    out := jsonb_build_object('items', (SELECT coalesce(jsonb_agg(jsonb_build_object('rate_id', x.rate_id, 'base', x.base, 'quote', x.quote,
                                          'rate', x.rate::text, 'valid_from', x.valid_from, 'created_by', x.created_by, 'reason', x.reason,
                                          'created_at', x.created_at) ORDER BY x.base, x.quote, x.valid_from DESC, x.rate_id DESC), '[]'::jsonb)
                                          FROM ccm.fx_rates x));
  WHEN 'config' THEN
    out := jsonb_build_object(
      'effective', (SELECT jsonb_object_agg(k2, ccm.ctl_cfg(k2)) FROM unnest(ARRAY['report_currency','ai_default_model','threshold_unprofitable',
                                                                                  'threshold_increase','threshold_quota']) k2),
      'history', (SELECT coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'key', c.key, 'value', c.value, 'valid_from', c.valid_from,
                                             'created_by', c.created_by, 'reason', c.reason, 'created_at', c.created_at) ORDER BY c.id DESC), '[]'::jsonb)
                    FROM ccm.ctl_config c));
  WHEN 'sales' THEN
    out := jsonb_build_object(
      'plans', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                  'plan_id', pl.plan_id, 'name', pl.name, 'active', pl.active, 'visibility', pl.visibility, 'bookable', pl.bookable,
                  'version', pl.version,
                  'included', jsonb_build_object('monthly_cap', pl.monthly_cap, 'daily_cap', pl.daily_cap, 'max_members', pl.max_members,
                                                 'max_contacts', pl.max_contacts, 'storage_bytes', pl.storage_bytes, 'features', pl.features),
                  'orgs', (SELECT count(*) FROM ccm.orgs o WHERE o.plan_id = pl.plan_id AND o.status <> 'ended'),
                  'prices', (SELECT coalesce(jsonb_agg(ccm.ctl_sale_json('plan', x.price_id) ORDER BY x.currency, x.region, x.billing_interval, x.valid_from DESC, x.price_id DESC), '[]'::jsonb)
                               FROM ccm.plan_prices x WHERE x.plan_id = pl.plan_id)) ORDER BY pl.plan_id), '[]'::jsonb) FROM ccm.plans pl),
      'addons', (SELECT coalesce(jsonb_agg(jsonb_build_object(
                  'addon_id', a.addon_id, 'name', a.name, 'active', a.active, 'visibility', a.visibility, 'bookable', a.bookable,
                  'prices', (SELECT coalesce(jsonb_agg(ccm.ctl_sale_json('addon', x.price_id) ORDER BY x.currency, x.region, x.billing_interval, x.valid_from DESC, x.price_id DESC), '[]'::jsonb)
                               FROM ccm.addon_prices x WHERE x.addon_id = a.addon_id)) ORDER BY a.addon_id), '[]'::jsonb) FROM ccm.addons a));
  WHEN 'agreements' THEN
    out := jsonb_build_object('items', (SELECT coalesce(jsonb_agg(ccm.ctl_sale_json('agreement', a.agreement_id) ORDER BY a.org_id, a.valid_from DESC, a.agreement_id DESC), '[]'::jsonb)
                                          FROM ccm.org_price_agreements a WHERE org IS NULL OR a.org_id = org),
                              'pricing', (SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', x.org_id, 'region', x.region, 'currency', x.currency,
                                            'updated_by', x.updated_by, 'updated_at', x.updated_at) ORDER BY x.org_id), '[]'::jsonb)
                                            FROM ccm.ctl_org_pricing x WHERE org IS NULL OR x.org_id = org));
  WHEN 'invoices' THEN
    out := jsonb_build_object('items', (SELECT coalesce(jsonb_agg(ccm.ctl_invoice_json(v) ORDER BY v.period_start DESC, v.created_at DESC), '[]'::jsonb)
                                          FROM ccm.provider_invoices v
                                         WHERE (NOT p ? 'month' OR (v.period_start <= ((m + interval '1 month')::date - 1) AND v.period_end >= m))
                                           AND (org IS NULL OR v.org_id = org)));
  ELSE
    PERFORM ccm.fail('not_found');
  END CASE;
  PERFORM ccm.op_log(op, 'view.controlling.' || _kind, org, NULL, NULL,
                     jsonb_strip_nulls(jsonb_build_object('month', CASE WHEN m IS NOT NULL THEN to_char(m, 'YYYY-MM') END)), NULL, _ip);
  RETURN out;
END $f$;

-- =====================================================================================================
-- Betreiber: Schreiben (nur operator_admin, Pflichtgrund, Protokoll ohne Beträge)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.admin_ctl_write(_tok bytea, _kind text, _d jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason');
        d jsonb := coalesce(_d, '{}'::jsonb); errs jsonb := '{}'::jsonb; who text; out jsonb; vf date; cur text; org text;
        nid bigint; ttype text; tid text; det jsonb := '{}'::jsonb; ct text; alloc text; jv jsonb; act boolean; pl ccm.plans; al ccm.ctl_alerts;
        inv ccm.provider_invoices; kkey text; keys text[];
        cost_types text[] := ARRAY['storage_gb_month','mail_regular_1000','mail_marketing_1000','mail_system_1000','mail_received_1000',
                                   'ai_tokens_in_1m','ai_tokens_out_1m','translation_tokens_1m','domain_month','mailbox_month',
                                   'payment','infrastructure_month','other_month'];
        re_region text := '^(\*|[A-Z]{2}|[a-z][a-z0-9_-]{1,29})$';
        re_ctrl text := '[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]';
BEGIN
  IF coalesce(jsonb_typeof(d), '') <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  who := 'operator:' || op.display_name;
  keys := CASE _kind
    WHEN 'cost_price' THEN ARRAY['cost_type','dimension','currency','unit_price_micros','percent_bp','allocation','org_id','label','valid_from']
    WHEN 'fx_rate' THEN ARRAY['base','quote','rate','valid_from']
    WHEN 'config' THEN ARRAY['key','value','valid_from']
    WHEN 'plan_sales' THEN ARRAY['plan_id','visibility','bookable']
    WHEN 'addon_sales' THEN ARRAY['addon_id','visibility','bookable']
    WHEN 'plan_price' THEN ARRAY['plan_id','currency','region','billing_interval','amount_minor','valid_from']
    WHEN 'addon_price' THEN ARRAY['addon_id','currency','region','billing_interval','amount_minor','valid_from']
    WHEN 'agreement' THEN ARRAY['org_id','plan_id','active','currency','billing_interval','amount_minor','valid_from','note']
    WHEN 'org_pricing' THEN ARRAY['org_id','region','currency']
    WHEN 'invoice' THEN ARRAY['provider','reference','period_start','period_end','amount_minor','currency','cost_type','allocation','org_id','note']
    WHEN 'invoice_void' THEN ARRAY['invoice_id']
    WHEN 'release' THEN ARRAY['kind','price_id','confirm']
    WHEN 'alert_ack' THEN ARRAY['alert_id']
    WHEN 'alert_close' THEN ARRAY['alert_id']
    WHEN 'collect' THEN ARRAY['org_id']
    ELSE NULL END;
  IF keys IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  FOR kkey IN SELECT jsonb_object_keys(d) LOOP
    IF NOT kkey = ANY (keys) THEN errs := errs || jsonb_build_object(kkey, 'unknown'); END IF;
  END LOOP;
  IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;

  CASE _kind
  -- ------------------------------------------------------------------ Einkaufspreis (neue Version)
  WHEN 'cost_price' THEN
    ct := ccm.ctl_str(d->'cost_type', '^[a-z0-9_]+$');
    IF ct IS NULL OR NOT ct = ANY (cost_types) THEN errs := errs || '{"cost_type": "invalid"}'; END IF;
    IF d ? 'dimension' AND ccm.ctl_str(d->'dimension', '^([a-z0-9][a-z0-9._-]{0,59})?$') IS NULL THEN errs := errs || '{"dimension": "invalid"}'; END IF;
    cur := ccm.ctl_str(d->'currency', '^[A-Z]{3}$');
    IF cur IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = cur) THEN errs := errs || '{"currency": "invalid"}'; END IF;
    IF ccm.ctl_int(d->'unit_price_micros', 0, 1000000000000000) IS NULL THEN errs := errs || '{"unit_price_micros": "invalid"}'; END IF;
    IF ct = 'payment' THEN
      IF ccm.ctl_int(d->'percent_bp', 0, 10000) IS NULL THEN errs := errs || '{"percent_bp": "required"}'; END IF;
    ELSIF d ? 'percent_bp' AND jsonb_typeof(d->'percent_bp') <> 'null' THEN errs := errs || '{"percent_bp": "invalid"}';
    END IF;
    alloc := ccm.ctl_str(d->'allocation', '^(equal|storage|sending|direct)$');
    IF ct IN ('infrastructure_month','other_month') THEN
      IF alloc IS NULL THEN errs := errs || '{"allocation": "required"}'; END IF;
    ELSIF d ? 'allocation' AND jsonb_typeof(d->'allocation') <> 'null' THEN errs := errs || '{"allocation": "invalid"}';
    END IF;
    org := ccm.ctl_str(d->'org_id', '^[a-z0-9][a-z0-9-]{1,39}$');
    IF alloc = 'direct' THEN
      IF org IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org) THEN errs := errs || '{"org_id": "invalid"}'; END IF;
    ELSIF d ? 'org_id' AND jsonb_typeof(d->'org_id') <> 'null' THEN errs := errs || '{"org_id": "invalid"}'; org := NULL;
    END IF;
    IF d ? 'label' AND jsonb_typeof(d->'label') <> 'null' AND (jsonb_typeof(d->'label') <> 'string' OR length(d->>'label') > 120 OR (d->>'label') ~ re_ctrl) THEN
      errs := errs || '{"label": "invalid"}';
    END IF;
    vf := ccm.ctl_date(d->>'valid_from');
    IF vf IS NULL THEN errs := errs || jsonb_build_object('valid_from', CASE WHEN d ? 'valid_from' THEN 'invalid' ELSE 'required' END); END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.cost_prices(cost_type, dimension, currency, unit_price_micros, percent_bp, allocation, org_id, label, valid_from, created_by, reason)
    VALUES (ct, coalesce(d->>'dimension', ''), cur, (d->>'unit_price_micros')::bigint,
            CASE WHEN ct = 'payment' THEN (d->>'percent_bp')::int END, CASE WHEN ct IN ('infrastructure_month','other_month') THEN alloc END,
            CASE WHEN alloc = 'direct' THEN org END, nullif(btrim(coalesce(d->>'label', '')), ''), vf, who, rsn)
    RETURNING price_id INTO nid;
    SELECT ccm.ctl_cost_price_json(x) INTO out FROM ccm.cost_prices x WHERE x.price_id = nid;
    ttype := 'cost_price'; tid := nid::text; det := jsonb_build_object('cost_type', ct, 'dimension', coalesce(d->>'dimension', ''), 'valid_from', vf);
  -- ------------------------------------------------------------------ Wechselkurs (neue Version)
  WHEN 'fx_rate' THEN
    IF ccm.ctl_str(d->'base', '^[A-Z]{3}$') IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = d->>'base') THEN errs := errs || '{"base": "invalid"}'; END IF;
    IF ccm.ctl_str(d->'quote', '^[A-Z]{3}$') IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = d->>'quote')
       OR d->>'quote' = d->>'base' THEN errs := errs || '{"quote": "invalid"}'; END IF;
    IF coalesce(ccm.ctl_str(d->'rate', '^\d{1,12}(\.\d{1,12})?$')::numeric, 0) <= 0 THEN errs := errs || '{"rate": "invalid"}'; END IF;
    vf := ccm.ctl_date(d->>'valid_from');
    IF vf IS NULL THEN errs := errs || jsonb_build_object('valid_from', CASE WHEN d ? 'valid_from' THEN 'invalid' ELSE 'required' END); END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.fx_rates(base, quote, rate, valid_from, created_by, reason) VALUES (d->>'base', d->>'quote', (d->>'rate')::numeric, vf, who, rsn)
    RETURNING rate_id INTO nid;
    SELECT jsonb_build_object('rate_id', x.rate_id, 'base', x.base, 'quote', x.quote, 'rate', x.rate::text, 'valid_from', x.valid_from,
                              'created_by', x.created_by, 'reason', x.reason, 'created_at', x.created_at) INTO out FROM ccm.fx_rates x WHERE x.rate_id = nid;
    ttype := 'fx_rate'; tid := nid::text; det := jsonb_build_object('pair', (d->>'base') || '/' || (d->>'quote'), 'valid_from', vf);
  -- ------------------------------------------------------------------ Einstellungen/Schwellen (neue Version)
  WHEN 'config' THEN
    kkey := d->>'key';
    IF kkey IS NULL OR kkey NOT IN ('report_currency','ai_default_model','threshold_unprofitable','threshold_increase','threshold_quota') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"key": "invalid"}}');
    END IF;
    jv := d->'value';
    IF jv IS NULL THEN PERFORM ccm.fail('invalid', '{"fields": {"value": "required"}}'); END IF;
    IF kkey = 'report_currency' THEN
      IF ccm.ctl_str(jv, '^[A-Z]{3}$') IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = jv #>> '{}') THEN errs := errs || '{"value": "invalid"}'; END IF;
    ELSIF kkey = 'ai_default_model' THEN
      IF ccm.ctl_str(jv, '^[a-z0-9][a-z0-9._-]{0,59}$') IS NULL THEN errs := errs || '{"value": "invalid"}'; END IF;
    ELSIF jsonb_typeof(jv) <> 'object' THEN
      errs := errs || '{"value": "invalid"}';
    ELSE
      FOR ct IN SELECT jsonb_object_keys(jv) LOOP
        IF NOT (ccm.ctl_cfg_default(kkey) ? ct) THEN errs := errs || jsonb_build_object('value.' || ct, 'unknown'); END IF;
      END LOOP;
      IF kkey = 'threshold_unprofitable' THEN
        IF jv ? 'min_contribution_minor' AND ccm.ctl_int(jv->'min_contribution_minor', -1000000000000000, 1000000000000000) IS NULL THEN errs := errs || '{"value.min_contribution_minor": "invalid"}'; END IF;
        IF jv ? 'min_margin_bp' AND jsonb_typeof(jv->'min_margin_bp') <> 'null' AND ccm.ctl_int(jv->'min_margin_bp', -1000000, 10000) IS NULL THEN errs := errs || '{"value.min_margin_bp": "invalid"}'; END IF;
        IF jv ? 'include_zero_revenue' AND jsonb_typeof(jv->'include_zero_revenue') <> 'boolean' THEN errs := errs || '{"value.include_zero_revenue": "invalid"}'; END IF;
      ELSIF kkey = 'threshold_increase' THEN
        IF jv ? 'factor_bp' AND ccm.ctl_int(jv->'factor_bp', 10001, 10000000) IS NULL THEN errs := errs || '{"value.factor_bp": "invalid"}'; END IF;
        IF jv ? 'window_days' AND ccm.ctl_int(jv->'window_days', 1, 90) IS NULL THEN errs := errs || '{"value.window_days": "invalid"}'; END IF;
        IF jv ? 'window_months' AND ccm.ctl_int(jv->'window_months', 1, 24) IS NULL THEN errs := errs || '{"value.window_months": "invalid"}'; END IF;
        IF jv ? 'min_quantity' AND ccm.ctl_int(jv->'min_quantity', 0, 1000000000000000) IS NULL THEN errs := errs || '{"value.min_quantity": "invalid"}'; END IF;
        IF jv ? 'metrics' AND (jsonb_typeof(jv->'metrics') <> 'array' OR jsonb_array_length(jv->'metrics') > 40
             OR EXISTS (SELECT 1 FROM jsonb_array_elements(jv->'metrics') e WHERE ccm.ctl_str(e, '^[a-z][a-z0-9_]{1,59}$') IS NULL)) THEN
          errs := errs || '{"value.metrics": "invalid"}';
        END IF;
      ELSIF kkey = 'threshold_quota' THEN
        IF jv ? 'warn_bp' AND ccm.ctl_int(jv->'warn_bp', 1, 10000) IS NULL THEN errs := errs || '{"value.warn_bp": "invalid"}'; END IF;
      END IF;
      jv := ccm.ctl_cfg(kkey) || jv;
    END IF;
    IF d ? 'valid_from' THEN
      vf := ccm.ctl_date(d->>'valid_from');
      IF vf IS NULL THEN errs := errs || '{"valid_from": "invalid"}'; END IF;
    END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.ctl_config(key, value, valid_from, created_by, reason)
    VALUES (kkey, jv, coalesce(vf::timestamp AT TIME ZONE 'UTC', now()), who, rsn) RETURNING id INTO nid;
    SELECT jsonb_build_object('id', c.id, 'key', c.key, 'value', c.value, 'valid_from', c.valid_from, 'created_by', c.created_by,
                              'reason', c.reason, 'created_at', c.created_at) INTO out FROM ccm.ctl_config c WHERE c.id = nid;
    ttype := 'ctl_config'; tid := nid::text; det := jsonb_build_object('key', kkey);
  -- ------------------------------------------------------------------ Sichtbarkeit Tarif/Zusatzpaket (nie buchbar)
  WHEN 'plan_sales', 'addon_sales' THEN
    IF d ? 'visibility' AND ccm.ctl_str(d->'visibility', '^(public|private|individual)$') IS NULL THEN errs := errs || '{"visibility": "invalid"}'; END IF;
    IF NOT d ? 'visibility' THEN errs := errs || '{"visibility": "required"}'; END IF;
    IF d ? 'bookable' AND d->'bookable' <> 'false'::jsonb THEN errs := errs || '{"bookable": "not_allowed"}'; END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    IF _kind = 'plan_sales' THEN
      UPDATE ccm.plans SET visibility = d->>'visibility' WHERE plan_id = d->>'plan_id' RETURNING * INTO pl;
      IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
      out := jsonb_build_object('plan_id', pl.plan_id, 'visibility', pl.visibility, 'bookable', pl.bookable);
      ttype := 'plan'; tid := pl.plan_id;
    ELSE
      UPDATE ccm.addons SET visibility = d->>'visibility', updated_at = now() WHERE addon_id = d->>'addon_id';
      IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
      SELECT jsonb_build_object('addon_id', a.addon_id, 'visibility', a.visibility, 'bookable', a.bookable) INTO out
        FROM ccm.addons a WHERE a.addon_id = d->>'addon_id';
      ttype := 'addon'; tid := d->>'addon_id';
    END IF;
    det := jsonb_build_object('visibility', d->>'visibility');
  -- ------------------------------------------------------------------ Verkaufspreis (neue Version, nicht freigegeben)
  WHEN 'plan_price', 'addon_price' THEN
    IF _kind = 'plan_price' THEN
      SELECT * INTO pl FROM ccm.plans WHERE plan_id = d->>'plan_id';
      IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    ELSIF NOT EXISTS (SELECT 1 FROM ccm.addons a WHERE a.addon_id = d->>'addon_id') THEN
      PERFORM ccm.fail('not_found');
    END IF;
    cur := ccm.ctl_str(d->'currency', '^[A-Z]{3}$');
    IF cur IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = cur) THEN errs := errs || '{"currency": "invalid"}'; END IF;
    IF d ? 'region' AND ccm.ctl_str(d->'region', re_region) IS NULL THEN errs := errs || '{"region": "invalid"}'; END IF;
    IF ccm.ctl_str(d->'billing_interval', '^(month|year)$') IS NULL THEN errs := errs || '{"billing_interval": "invalid"}'; END IF;
    IF ccm.ctl_int(d->'amount_minor', 0, 10000000000000) IS NULL THEN errs := errs || '{"amount_minor": "invalid"}'; END IF;
    vf := ccm.ctl_date(d->>'valid_from');
    IF vf IS NULL THEN errs := errs || jsonb_build_object('valid_from', CASE WHEN d ? 'valid_from' THEN 'invalid' ELSE 'required' END); END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    IF _kind = 'plan_price' THEN
      INSERT INTO ccm.plan_prices(plan_id, plan_version, currency, region, billing_interval, amount_minor, valid_from, created_by, reason)
      VALUES (pl.plan_id, pl.version, cur, coalesce(d->>'region', '*'), d->>'billing_interval', (d->>'amount_minor')::bigint, vf, who, rsn)
      RETURNING price_id INTO nid;
      out := ccm.ctl_sale_json('plan', nid); ttype := 'plan_price'; tid := nid::text;
      det := jsonb_build_object('plan_id', pl.plan_id, 'currency', cur, 'region', coalesce(d->>'region', '*'), 'valid_from', vf);
    ELSE
      INSERT INTO ccm.addon_prices(addon_id, currency, region, billing_interval, amount_minor, valid_from, created_by, reason)
      VALUES (d->>'addon_id', cur, coalesce(d->>'region', '*'), d->>'billing_interval', (d->>'amount_minor')::bigint, vf, who, rsn)
      RETURNING price_id INTO nid;
      out := ccm.ctl_sale_json('addon', nid); ttype := 'addon_price'; tid := nid::text;
      det := jsonb_build_object('addon_id', d->>'addon_id', 'currency', cur, 'region', coalesce(d->>'region', '*'), 'valid_from', vf);
    END IF;
  -- ------------------------------------------------------------------ Individuelle Vereinbarung (neue Version, nicht freigegeben)
  WHEN 'agreement' THEN
    org := ccm.ctl_str(d->'org_id', '^[a-z0-9][a-z0-9-]{1,39}$');
    IF org IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org) THEN errs := errs || '{"org_id": "invalid"}'; END IF;
    IF d ? 'plan_id' AND jsonb_typeof(d->'plan_id') <> 'null' AND NOT EXISTS (SELECT 1 FROM ccm.plans p2 WHERE p2.plan_id = d->>'plan_id') THEN
      errs := errs || '{"plan_id": "invalid"}';
    END IF;
    IF d ? 'active' AND jsonb_typeof(d->'active') <> 'boolean' THEN errs := errs || '{"active": "invalid"}'; END IF;
    act := CASE WHEN jsonb_typeof(d->'active') = 'boolean' THEN (d->>'active')::boolean ELSE true END;
    IF act OR d ? 'currency' THEN
      cur := ccm.ctl_str(d->'currency', '^[A-Z]{3}$');
      IF cur IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = cur) THEN errs := errs || '{"currency": "invalid"}'; END IF;
    END IF;
    IF act OR d ? 'billing_interval' THEN
      IF ccm.ctl_str(d->'billing_interval', '^(month|year)$') IS NULL THEN errs := errs || '{"billing_interval": "invalid"}'; END IF;
    END IF;
    IF act OR d ? 'amount_minor' THEN
      IF ccm.ctl_int(d->'amount_minor', 0, 10000000000000) IS NULL THEN errs := errs || '{"amount_minor": "invalid"}'; END IF;
    END IF;
    IF d ? 'note' AND jsonb_typeof(d->'note') <> 'null' AND (jsonb_typeof(d->'note') <> 'string' OR length(d->>'note') > 500 OR (d->>'note') ~ re_ctrl) THEN
      errs := errs || '{"note": "invalid"}';
    END IF;
    vf := ccm.ctl_date(d->>'valid_from');
    IF vf IS NULL THEN errs := errs || jsonb_build_object('valid_from', CASE WHEN d ? 'valid_from' THEN 'invalid' ELSE 'required' END); END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.org_price_agreements(org_id, plan_id, active, currency, billing_interval, amount_minor, valid_from, note, created_by, reason)
    VALUES (org, nullif(d->>'plan_id', ''), act, cur, d->>'billing_interval',
            (d->>'amount_minor')::bigint, vf, nullif(btrim(coalesce(d->>'note', '')), ''), who, rsn)
    RETURNING agreement_id INTO nid;
    out := ccm.ctl_sale_json('agreement', nid); ttype := 'price_agreement'; tid := nid::text;
    det := jsonb_build_object('active', act, 'valid_from', vf);
  -- ------------------------------------------------------------------ Preisprofil (Region, Währung) einer Organisation
  WHEN 'org_pricing' THEN
    org := d->>'org_id';
    IF org IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org) THEN PERFORM ccm.fail('not_found'); END IF;
    IF ccm.ctl_str(d->'region', re_region) IS NULL THEN errs := errs || jsonb_build_object('region', CASE WHEN d ? 'region' THEN 'invalid' ELSE 'required' END); END IF;
    IF d ? 'currency' AND jsonb_typeof(d->'currency') <> 'null' THEN
      cur := ccm.ctl_str(d->'currency', '^[A-Z]{3}$');
      IF cur IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = cur) THEN errs := errs || '{"currency": "invalid"}'; END IF;
    END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.ctl_org_pricing AS x (org_id, region, currency, updated_by) VALUES (org, d->>'region', cur, who)
    ON CONFLICT (org_id) DO UPDATE SET region = excluded.region, currency = excluded.currency, updated_by = excluded.updated_by, updated_at = now();
    SELECT jsonb_build_object('org_id', x.org_id, 'region', x.region, 'currency', x.currency, 'updated_by', x.updated_by, 'updated_at', x.updated_at)
      INTO out FROM ccm.ctl_org_pricing x WHERE x.org_id = org;
    ttype := 'org_pricing'; tid := org; det := jsonb_build_object('region', d->>'region', 'currency', cur);
  -- ------------------------------------------------------------------ Anbieterrechnung (tatsächliche Kosten)
  WHEN 'invoice' THEN
    IF ccm.ctl_str(d->'provider', '^[A-Za-z0-9][A-Za-z0-9 ._&-]{0,59}$') IS NULL THEN errs := errs || '{"provider": "invalid"}'; END IF;
    IF d ? 'reference' AND jsonb_typeof(d->'reference') <> 'null' AND (jsonb_typeof(d->'reference') <> 'string' OR length(d->>'reference') > 100 OR (d->>'reference') ~ re_ctrl) THEN
      errs := errs || '{"reference": "invalid"}';
    END IF;
    IF ccm.ctl_date(d->>'period_start') IS NULL THEN errs := errs || '{"period_start": "invalid"}'; END IF;
    IF ccm.ctl_date(d->>'period_end') IS NULL OR ccm.ctl_date(d->>'period_end') < ccm.ctl_date(d->>'period_start')
       OR ccm.ctl_date(d->>'period_end') - ccm.ctl_date(d->>'period_start') > 400 THEN errs := errs || '{"period_end": "invalid"}'; END IF;
    IF ccm.ctl_int(d->'amount_minor', 0, 10000000000000) IS NULL THEN errs := errs || '{"amount_minor": "invalid"}'; END IF;
    cur := ccm.ctl_str(d->'currency', '^[A-Z]{3}$');
    IF cur IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.ctl_currencies c WHERE c.code = cur) THEN errs := errs || '{"currency": "invalid"}'; END IF;
    ct := ccm.ctl_str(d->'cost_type', '^[a-z0-9_]+$');
    IF ct IS NULL OR NOT ct = ANY (cost_types) THEN errs := errs || '{"cost_type": "invalid"}'; END IF;
    alloc := ccm.ctl_str(d->'allocation', '^(equal|storage|sending|direct)$');
    IF alloc IS NULL THEN errs := errs || '{"allocation": "invalid"}'; END IF;
    org := ccm.ctl_str(d->'org_id', '^[a-z0-9][a-z0-9-]{1,39}$');
    IF alloc = 'direct' AND (org IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org)) THEN errs := errs || '{"org_id": "invalid"}'; END IF;
    IF alloc IS DISTINCT FROM 'direct' AND d ? 'org_id' AND jsonb_typeof(d->'org_id') <> 'null' THEN errs := errs || '{"org_id": "invalid"}'; END IF;
    IF d ? 'note' AND jsonb_typeof(d->'note') <> 'null' AND (jsonb_typeof(d->'note') <> 'string' OR length(d->>'note') > 500 OR (d->>'note') ~ re_ctrl) THEN
      errs := errs || '{"note": "invalid"}';
    END IF;
    IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs)); END IF;
    INSERT INTO ccm.provider_invoices(provider, reference, period_start, period_end, amount_minor, currency, cost_type, allocation, org_id,
                                      note, created_by, reason)
    VALUES (d->>'provider', nullif(btrim(coalesce(d->>'reference', '')), ''), ccm.ctl_date(d->>'period_start'), ccm.ctl_date(d->>'period_end'),
            (d->>'amount_minor')::bigint, cur, ct, alloc, CASE WHEN alloc = 'direct' THEN org END,
            nullif(btrim(coalesce(d->>'note', '')), ''), who, rsn)
    RETURNING * INTO inv;
    out := ccm.ctl_invoice_json(inv); ttype := 'provider_invoice'; tid := inv.invoice_id::text;
    org := inv.org_id; det := jsonb_build_object('provider', inv.provider, 'cost_type', ct, 'allocation', alloc);
  WHEN 'invoice_void' THEN
    BEGIN
      SELECT * INTO inv FROM ccm.provider_invoices WHERE invoice_id = (d->>'invoice_id')::uuid FOR UPDATE;
    EXCEPTION WHEN invalid_text_representation THEN PERFORM ccm.fail('not_found');
    END;
    IF inv.invoice_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
    IF inv.voided_at IS NOT NULL THEN PERFORM ccm.fail('invalid_state', '{"reason": "already_voided"}'); END IF;
    UPDATE ccm.provider_invoices SET voided_at = now(), voided_by = who, void_reason = rsn WHERE invoice_id = inv.invoice_id RETURNING * INTO inv;
    out := ccm.ctl_invoice_json(inv); ttype := 'provider_invoice'; tid := inv.invoice_id::text; org := inv.org_id;
  -- ------------------------------------------------------------------ Freigabe einer Preisversion (Mandant sieht den Preis)
  WHEN 'release' THEN
    IF d->>'kind' NOT IN ('plan','addon','agreement') THEN PERFORM ccm.fail('not_found'); END IF;
    nid := ccm.ctl_int(d->'price_id', 1, 9000000000000000000);
    IF nid IS NULL OR ccm.ctl_sale_json(d->>'kind', nid) IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
    IF (ccm.ctl_sale_json(d->>'kind', nid)->>'released')::boolean THEN PERFORM ccm.fail('invalid_state', '{"reason": "already_released"}'); END IF;
    IF d->>'confirm' IS DISTINCT FROM ('RELEASE ' || nid) THEN
      PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'RELEASE ' || nid));
    END IF;
    IF d->>'kind' = 'plan' THEN UPDATE ccm.plan_prices SET released_at = now(), released_by = who WHERE price_id = nid;
    ELSIF d->>'kind' = 'addon' THEN UPDATE ccm.addon_prices SET released_at = now(), released_by = who WHERE price_id = nid;
    ELSE UPDATE ccm.org_price_agreements SET released_at = now(), released_by = who WHERE agreement_id = nid RETURNING org_id INTO org;
    END IF;
    out := ccm.ctl_sale_json(d->>'kind', nid); ttype := (d->>'kind') || '_price'; tid := nid::text;
  -- ------------------------------------------------------------------ Warnungen bestätigen/schließen
  WHEN 'alert_ack', 'alert_close' THEN
    BEGIN
      SELECT * INTO al FROM ccm.ctl_alerts WHERE alert_id = (d->>'alert_id')::uuid FOR UPDATE;
    EXCEPTION WHEN invalid_text_representation THEN PERFORM ccm.fail('not_found');
    END;
    IF al.alert_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
    IF _kind = 'alert_ack' THEN
      IF al.status <> 'open' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', al.status)); END IF;
      UPDATE ccm.ctl_alerts SET status = 'acknowledged', acknowledged_by = who, acknowledged_at = now() WHERE alert_id = al.alert_id RETURNING * INTO al;
    ELSE
      IF al.status = 'closed' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', al.status)); END IF;
      UPDATE ccm.ctl_alerts SET status = 'closed', closed_by = who, closed_at = now(), close_reason = rsn WHERE alert_id = al.alert_id RETURNING * INTO al;
    END IF;
    out := ccm.ctl_alert_json(al, true); ttype := 'ctl_alert'; tid := al.alert_id::text; org := al.org_id;
    det := jsonb_build_object('kind', al.kind, 'metric', al.metric, 'period', al.period);
  -- ------------------------------------------------------------------ Sofort berechnen (ohne Stundendrossel)
  WHEN 'collect' THEN
    org := d->>'org_id';
    IF org IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = org) THEN PERFORM ccm.fail('not_found'); END IF;
    out := ccm.ctl_collect_now(org);
    out := out || jsonb_build_object('alerts', ccm.ctl_alerts_eval(org, (now() AT TIME ZONE 'UTC')::date, NULL), 'org_id', org);
    ttype := 'org'; tid := org;
  END CASE;
  PERFORM ccm.op_log(op, 'controlling.' || _kind, org, ttype, tid, det || jsonb_build_object('reason', rsn), NULL, _ip);
  RETURN out;
END $f$;

-- =====================================================================================================
-- Pilotorganisation SheSlays: individueller, nicht buchbarer Tarif und kostenlose Vereinbarung (nicht freigegeben).
-- Der Tarif ist eine Kopie der heute wirksamen Grenzen/Funktionen. Die Zuordnung (orgs.plan_id) ändert diese Migration NICHT:
-- spätere Migrationen erweitern ausdrücklich den Tarif 'pilot' (z. B. neue Funktionsschlüssel) – nach einer Zuordnung würde
-- SheSlays davon abgekoppelt. Betreiberschritt siehe docs/CONTROLLING.md.
-- =====================================================================================================
INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, active, daily_cap, max_members, max_contacts, storage_bytes, visibility)
SELECT 'sheslays-pilot', 'SheSlays Pilot (individuell)', p.monthly_cap, p.features, true, p.daily_cap, p.max_members, p.max_contacts,
       p.storage_bytes, 'individual'
  FROM ccm.plans p WHERE p.plan_id = coalesce((SELECT o.plan_id FROM ccm.orgs o WHERE o.org_id = 'sheslays'), 'pilot')
ON CONFLICT (plan_id) DO NOTHING;

INSERT INTO ccm.org_price_agreements(org_id, plan_id, active, currency, billing_interval, amount_minor, valid_from, note, created_by, reason)
SELECT o.org_id, 'sheslays-pilot', true, 'EUR', 'month', 0, date_trunc('month', o.created_at AT TIME ZONE 'UTC')::date,
       'Pilot: kostenlos', 'migration-198', 'Pilotvereinbarung SheSlays (kostenlos), angelegt durch Migration 198'
  FROM ccm.orgs o
 WHERE o.org_id = 'sheslays' AND EXISTS (SELECT 1 FROM ccm.plans p WHERE p.plan_id = 'sheslays-pilot')
   AND NOT EXISTS (SELECT 1 FROM ccm.org_price_agreements a WHERE a.org_id = 'sheslays');

-- =====================================================================================================
-- Rechte auf Funktionen: alles Neue erst PUBLIC entziehen, dann gezielt freigeben
-- =====================================================================================================
DO $$
DECLARE f record;
BEGIN
  FOR f IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'ccm' AND (p.proname LIKE 'ctl\_%' OR p.proname LIKE 'admin\_ctl\_%' OR p.proname = 'org_plan_price') LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f.sig);
  END LOOP;
END $$;
GRANT EXECUTE ON FUNCTION ccm.admin_ctl_read(bytea, text, jsonb, inet), ccm.admin_ctl_write(bytea, text, jsonb, text, inet),
  ccm.org_plan_price(text) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.ctl_collect_due(int) TO ccm_worker;
RESET ROLE;
