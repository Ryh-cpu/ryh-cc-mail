-- RyhCC Mail – Strang Betreiber-Admin: Betreiberidentität (getrennt von Mandantenrollen), MFA-Nachweis an der Sitzung,
-- mandantenübergreifende Übersichten nur über SECURITY DEFINER-Funktionen mit Betreiberprüfung, Betreiberaktionen mit Pflichtgrund
-- und Protokoll, flexible Tarife ohne Preise (Versionen, Feature-Schalter je Tarif und je Organisation), Zustellqualität je Tag,
-- technische Fehler (ops_events).
--
-- Grundsätze
--   * Betreiber stehen in ccm.operators (Identität = issuer + subject wie ccm.users). Anlegen nur über deploy/ops/operator.sh.
--   * Die API übergibt nie eine Benutzer-ID, sondern den Hash des Sitzungstokens (_tok). Jede admin_*-Funktion prüft selbst:
--     Sitzung gültig (Ablauf, 2 h Leerlauf), Konto aktiv, Betreiber aktiv; schreibende zusätzlich Rolle operator_admin.
--     Wer kein Betreiber ist, bekommt 'not_found' (die API antwortet 404 und verrät nicht, dass es den Bereich gibt).
--   * Der MFA-Nachweis (ccm.sessions.mfa) wird in der API geprüft (403 mfa_required); gesetzt wird er bei der Anmeldung über
--     ccm.session_set_mfa (docs/patches/app-admin.patch).
--   * RLS bleibt für ccm_app unverändert; mandantenübergreifend liest nur der Eigentümer innerhalb dieser Funktionen.
--   * Protokoll: jede Betreiberhandlung (auch Lesen) in ccm.audit mit org_id NULL, actor_label 'operator:<operator_id>',
--     details.org = betroffene Organisation, details.reason = Pflichtgrund. Schreibende Handlungen erzeugen zusätzlich einen
--     Eintrag im Protokoll der Organisation (actor 'operator', ohne Grund und ohne Namen) – Transparenz für den Mandanten.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Betreiber und MFA
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.operators (
  operator_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  identity_issuer text NOT NULL,
  identity_subject text NOT NULL,
  display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 120),
  role text NOT NULL CHECK (role IN ('operator_admin','operator_support','operator_readonly')),
  active boolean NOT NULL DEFAULT true,
  created_by text NOT NULL DEFAULT 'operator.sh',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (identity_issuer, identity_subject));
ALTER TABLE ccm.operators ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.operators FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.operators;
CREATE POLICY system ON ccm.operators TO ccm_owner USING (true) WITH CHECK (true);

-- MFA-Nachweis der Anmeldung (amr aus dem ID-Token). Standard false; alte Sitzungen gelten als ohne MFA.
ALTER TABLE ccm.sessions ADD COLUMN IF NOT EXISTS mfa boolean NOT NULL DEFAULT false;

-- Von /auth/callback direkt nach dem Anlegen der Sitzung aufgerufen. Nur hochsetzen, nur in den ersten 5 Minuten der Sitzung.
-- Zitadel-amr: pwd, mfa, otp, u2f, user, hwk, swk. Als MFA gelten mfa/otp/u2f/webauthn sowie Passkey (user + hwk|swk).
CREATE OR REPLACE FUNCTION ccm.session_set_mfa(_tok bytea, _amr text[]) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a text[] := ARRAY(SELECT lower(btrim(x)) FROM unnest(coalesce(_amr, '{}'::text[])) x);
BEGIN
  IF NOT (a && ARRAY['mfa','otp','u2f','webauthn'] OR (a && ARRAY['hwk','swk'] AND 'user' = ANY (a))) THEN RETURN false; END IF;
  UPDATE ccm.sessions SET mfa = true WHERE token_hash = _tok AND created_at > now() - interval '5 minutes';
  RETURN FOUND;
END $f$;

-- Betreiber zur Sitzung (für die API: 404/403-Entscheidung, /api/admin/me). Aktualisiert last_seen wie session_resolve.
-- Verlangt keine Mitgliedschaft: die Betreiberrolle hängt an der Identität, nicht an der Organisation der Sitzung.
CREATE OR REPLACE FUNCTION ccm.operator_resolve(_tok bytea)
RETURNS TABLE(operator_id uuid, user_id uuid, display_name text, role text, mfa boolean, session_org text)
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.sessions s SET last_seen = now()
    FROM ccm.users u, ccm.operators op
   WHERE s.token_hash = _tok AND s.expires_at > now() AND s.last_seen > now() - interval '2 hours'
     AND u.user_id = s.user_id AND u.status = 'active'
     AND op.identity_issuer = u.identity_issuer AND op.identity_subject = u.identity_subject AND op.active
  RETURNING op.operator_id, u.user_id, op.display_name, op.role, s.mfa, s.org_id $f$;

-- Interne Prüfung in jeder admin_*-Funktion
CREATE OR REPLACE FUNCTION ccm.op_auth(_tok bytea, _write boolean) RETURNS ccm.operators
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.operators;
BEGIN
  SELECT op.* INTO o FROM ccm.sessions s JOIN ccm.users u ON u.user_id = s.user_id
    JOIN ccm.operators op ON op.identity_issuer = u.identity_issuer AND op.identity_subject = u.identity_subject
   WHERE s.token_hash = _tok AND s.expires_at > now() AND s.last_seen > now() - interval '2 hours'
     AND u.status = 'active' AND op.active;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _write AND o.role <> 'operator_admin' THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN o;
END $f$;

-- Pflichtgrund: 5–500 Zeichen, ohne Steuerzeichen
CREATE OR REPLACE FUNCTION ccm.op_text(_v text, _min int, _max int, _field text) RETURNS text
LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE v text := btrim(coalesce(_v, ''));
BEGIN
  IF length(v) < _min OR length(v) > _max OR v ~ '[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]' THEN
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object(_field, CASE WHEN v = '' THEN 'required' ELSE 'invalid' END)));
  END IF;
  RETURN v;
END $f$;

-- Protokoll einer Betreiberhandlung (siehe Kopf). _public NULL = kein Eintrag im Protokoll der Organisation.
CREATE OR REPLACE FUNCTION ccm.op_log(_o ccm.operators, _action text, _org text, _ttype text, _tid text, _details jsonb,
                                      _public jsonb, _ip inet)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  PERFORM ccm.log(NULL, NULL, 'operator:' || _o.operator_id::text, 'admin.' || _action, _ttype, _tid,
                  coalesce(_details, '{}'::jsonb) || jsonb_build_object('org', _org, 'operator', _o.display_name,
                                                                         'operator_role', _o.role), _ip);
  IF _public IS NOT NULL AND _org IS NOT NULL THEN
    PERFORM ccm.log(_org, NULL, 'operator', _action, _ttype, _tid, _public || '{"console": true}'::jsonb, NULL);
  END IF;
END $f$;

-- Betreiberhandlungen je Organisation schnell finden (Konsole und Skripte)
CREATE INDEX IF NOT EXISTS audit_operator_org ON ccm.audit ((coalesce(details->>'org', org_id)), id DESC)
  WHERE actor_label LIKE 'operator%';

-- =====================================================================================================
-- Tarife: flexibel, ohne Preise. Versionen über Trigger (gilt auch für deploy/ops/plan.sh).
-- =====================================================================================================
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS active boolean NOT NULL DEFAULT true;      -- inaktiv: nicht neu zuweisbar
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS daily_cap int CHECK (daily_cap > 0);       -- zusätzliche Tagesgrenze (NULL = keine)
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS version int NOT NULL DEFAULT 1;
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS updated_by text;

CREATE TABLE IF NOT EXISTS ccm.plan_history (
  plan_id text NOT NULL REFERENCES ccm.plans(plan_id),
  version int NOT NULL,
  snapshot jsonb NOT NULL,
  changed_by text,
  reason text CHECK (length(reason) <= 500),
  changed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (plan_id, version));
ALTER TABLE ccm.plan_history ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.plan_history FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.plan_history;
CREATE POLICY system ON ccm.plan_history TO ccm_owner USING (true) WITH CHECK (true);

INSERT INTO ccm.plan_history(plan_id, version, snapshot, changed_by, reason)
SELECT p.plan_id, p.version, to_jsonb(p), 'migration-090', NULL FROM ccm.plans p
ON CONFLICT DO NOTHING;

-- Wer/warum: aus der Transaktion (set_config('ccm.actor'|'ccm.reason', …, true)), sonst Datenbankbenutzer
CREATE OR REPLACE FUNCTION ccm.plans_version() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF (NEW.name, NEW.monthly_cap, NEW.features, NEW.external_ref, NEW.price_ref, NEW.max_members, NEW.max_contacts,
        NEW.storage_bytes, NEW.active, NEW.daily_cap)
       IS NOT DISTINCT FROM
       (OLD.name, OLD.monthly_cap, OLD.features, OLD.external_ref, OLD.price_ref, OLD.max_members, OLD.max_contacts,
        OLD.storage_bytes, OLD.active, OLD.daily_cap) THEN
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

CREATE OR REPLACE FUNCTION ccm.plans_history() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'INSERT' OR NEW.version <> OLD.version THEN
    INSERT INTO ccm.plan_history(plan_id, version, snapshot, changed_by, reason)
    VALUES (NEW.plan_id, NEW.version, to_jsonb(NEW), NEW.updated_by, left(nullif(current_setting('ccm.reason', true), ''), 500))
    ON CONFLICT DO NOTHING;
  END IF;
  RETURN NULL;
END $f$;

DROP TRIGGER IF EXISTS plans_version ON ccm.plans;
CREATE TRIGGER plans_version BEFORE INSERT OR UPDATE ON ccm.plans FOR EACH ROW EXECUTE FUNCTION ccm.plans_version();
DROP TRIGGER IF EXISTS plans_history ON ccm.plans;
CREATE TRIGGER plans_history AFTER INSERT OR UPDATE ON ccm.plans FOR EACH ROW EXECUTE FUNCTION ccm.plans_history();

-- Monatsgrenze je Organisation (Vertrag), überschreibt den Tarif. NULL = Tarif.
ALTER TABLE ccm.org_limits ADD COLUMN IF NOT EXISTS monthly_cap_override int CHECK (monthly_cap_override >= 0);

-- Feature-Schalter je Organisation (überschreibt plans.features)
CREATE TABLE IF NOT EXISTS ccm.org_feature_overrides (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  feature text NOT NULL CHECK (feature ~ '^[a-z][a-z0-9_]{1,39}$'),
  enabled boolean NOT NULL,
  set_by text NOT NULL,
  reason text CHECK (length(reason) <= 500),
  set_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, feature));

-- =====================================================================================================
-- Domainprüfungen (DNS): Ergebnisse von Betreiber/Skript/Provider. Keine DNS-Abfrage im Kern (keine Bibliothek, kein TXT
-- über die Standardbibliothek); eine automatische Prüfung kann später Zeilen mit source 'provider' oder 'ops' schreiben.
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.domain_checks (
  check_id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  sender_id uuid NOT NULL REFERENCES ccm.sender_identities(sender_id),
  domain text NOT NULL,
  spf text NOT NULL CHECK (spf IN ('pass','fail','missing','unknown')),
  dkim text NOT NULL CHECK (dkim IN ('pass','fail','missing','unknown')),
  dmarc text NOT NULL CHECK (dmarc IN ('pass','fail','missing','unknown')),
  source text NOT NULL CHECK (source IN ('manual','ops','provider')),
  note text CHECK (length(note) <= 300),
  checked_by text NOT NULL,
  checked_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS domain_checks_sender ON ccm.domain_checks(sender_id, checked_at DESC);

-- =====================================================================================================
-- Zustellqualität je Organisation und Tag (UTC), aus send_jobs/message_recipients (Status aus den Zustellereignissen)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.quality_daily (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  day date NOT NULL,
  sent int NOT NULL DEFAULT 0,          -- vom Provider angenommen (sent, delivered, delayed, bounced, complained)
  delivered int NOT NULL DEFAULT 0,
  bounced int NOT NULL DEFAULT 0,
  complained int NOT NULL DEFAULT 0,
  failed int NOT NULL DEFAULT 0,        -- failed + unknown
  suppressed int NOT NULL DEFAULT 0,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, day));

-- =====================================================================================================
-- Technische Fehler und Warnungen: dedupliziert je (Komponente, Code, Organisation, Tag); nie Inhalte oder Adressen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ops_events (
  id bigserial PRIMARY KEY,
  day date NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::date,
  level text NOT NULL CHECK (level IN ('info','warn','error')),
  component text NOT NULL CHECK (component ~ '^[a-z][a-z0-9_.-]{0,39}$'),
  code text NOT NULL CHECK (code ~ '^[a-z][a-z0-9_.:-]{0,79}$'),
  org_id text REFERENCES ccm.orgs(org_id),
  count int NOT NULL DEFAULT 1,
  first_seen timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ops_events_dedup UNIQUE NULLS NOT DISTINCT (component, code, org_id, day));
CREATE INDEX IF NOT EXISTS ops_events_recent ON ccm.ops_events(last_seen DESC);

-- RLS für die neuen Tabellen (kein Grant an ccm_app/ccm_worker: Zugriff nur über Funktionen)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['org_feature_overrides','domain_checks','quality_daily','ops_events'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
REVOKE ALL ON ccm.operators, ccm.plan_history, ccm.org_feature_overrides, ccm.domain_checks, ccm.quality_daily, ccm.ops_events
  FROM PUBLIC;

-- Fehler/Warnung melden. Für API und Worker freigegeben (Integration: siehe api/fragments/admin.yaml, Abschnitt ops_event).
CREATE OR REPLACE FUNCTION ccm.level_rank(_l text) RETURNS int LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE _l WHEN 'error' THEN 3 WHEN 'warn' THEN 2 WHEN 'info' THEN 1 ELSE 0 END $f$;

CREATE OR REPLACE FUNCTION ccm.ops_event(_component text, _code text, _org text DEFAULT NULL, _level text DEFAULT 'error')
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o text;
BEGIN
  IF _level IS NULL OR _level NOT IN ('info','warn','error') OR _component IS NULL OR _component !~ '^[a-z][a-z0-9_.-]{0,39}$'
     OR _code IS NULL OR _code !~ '^[a-z][a-z0-9_.:-]{0,79}$' THEN
    PERFORM ccm.fail('invalid');
  END IF;
  SELECT org_id INTO o FROM ccm.orgs WHERE org_id = _org;     -- unbekannte Organisation: ohne Zuordnung zählen
  INSERT INTO ccm.ops_events AS e (level, component, code, org_id) VALUES (_level, _component, _code, o)
  ON CONFLICT ON CONSTRAINT ops_events_dedup DO UPDATE
     SET count = e.count + 1, last_seen = now(),
         level = CASE WHEN ccm.level_rank(excluded.level) > ccm.level_rank(e.level) THEN excluded.level ELSE e.level END;
END $f$;

-- =====================================================================================================
-- Limits: gemeinsame Berechnung ohne Mandantenprüfung (nur intern) und effective_limits darauf (gleiche Signatur)
-- Wirksam: Tag = kleinstes aus Aufwärmstufe, Vertrag (org_limits.contract_daily_cap), Tarif (plans.daily_cap);
--          Monat = org_limits.monthly_cap_override, sonst Tarif.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.usage_raw(_org text, _since timestamptz) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce(sum(quantity), 0)::int FROM ccm.usage_ledger
   WHERE org_id = _org AND at >= _since AND kind IN ('email_reserved','email_released') $f$;

CREATE OR REPLACE FUNCTION ccm.limits_of(_org text)
RETURNS TABLE(daily_cap int, hourly_cap int, monthly_cap int, used_today int, used_month int, resets_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT least(w.daily_cap, coalesce(l.contract_daily_cap, w.daily_cap), coalesce(p.daily_cap, w.daily_cap)),
         w.hourly_cap,
         coalesce(l.monthly_cap_override, p.monthly_cap),
         ccm.usage_raw(_org, date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
         ccm.usage_raw(_org, date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
         (date_trunc('day', now() AT TIME ZONE 'UTC') + interval '1 day') AT TIME ZONE 'UTC'
    FROM ccm.org_limits l JOIN ccm.warmup_stages w ON w.stage = l.warmup_stage
    JOIN ccm.orgs o ON o.org_id = l.org_id JOIN ccm.plans p ON p.plan_id = o.plan_id
   WHERE l.org_id = _org $f$;

CREATE OR REPLACE FUNCTION ccm.effective_limits(_org text)
RETURNS TABLE(daily_cap int, hourly_cap int, monthly_cap int, used_today int, used_month int, resets_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT * FROM ccm.limits_of(_org) WHERE ccm.org_guard(_org) $f$;

-- =====================================================================================================
-- Feature-Schalter (für alle Stränge)
--   ccm.org_feature(_org text, _feature text) -> boolean   Override je Organisation, sonst plans.features, sonst false
--   ccm.org_features(_org text) -> jsonb                    alle wirksamen Schalter {"campaigns": true, …}
-- Bekannte Schlüssel: campaigns, automation, events, tracking, custom_fields, forms, api_access, inbox, attachments,
-- contacts_import (weitere erlaubt: ^[a-z][a-z0-9_]{1,39}$, Wert boolean).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.feature_flags(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each(p.features) e WHERE jsonb_typeof(e.value) = 'boolean'),
                  '{}'::jsonb)
      || coalesce((SELECT jsonb_object_agg(f.feature, to_jsonb(f.enabled)) FROM ccm.org_feature_overrides f WHERE f.org_id = _org),
                  '{}'::jsonb)
    FROM ccm.orgs o JOIN ccm.plans p ON p.plan_id = o.plan_id WHERE o.org_id = _org $f$;

CREATE OR REPLACE FUNCTION ccm.org_features(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN coalesce(ccm.feature_flags(_org), '{}'::jsonb);
END $f$;

CREATE OR REPLACE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN coalesce((ccm.feature_flags(_org)->>_feature)::boolean, false);
END $f$;

-- =====================================================================================================
-- Worker: Qualität je Tag (idempotent) und Warnungen
-- =====================================================================================================
-- Rechnet die letzten _days Tage (UTC, inkl. heute) neu. -> Zahl neu angelegter oder geänderter Tageszeilen
CREATE OR REPLACE FUNCTION ccm.quality_aggregate(_days int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int; since date := (now() AT TIME ZONE 'UTC')::date - (least(greatest(coalesce(_days, 3), 1), 400) - 1);
BEGIN
  WITH agg AS (
    SELECT j.org_id, (coalesce(j.sent_at, j.created_at) AT TIME ZONE 'UTC')::date AS day,
           count(*) FILTER (WHERE mr.status IN ('sent','delivered','delayed','bounced','complained'))::int AS sent,
           count(*) FILTER (WHERE mr.status = 'delivered')::int AS delivered,
           count(*) FILTER (WHERE mr.status = 'bounced')::int AS bounced,
           count(*) FILTER (WHERE mr.status = 'complained')::int AS complained,
           count(*) FILTER (WHERE mr.status IN ('failed','unknown'))::int AS failed,
           count(*) FILTER (WHERE mr.status = 'suppressed')::int AS suppressed
      FROM ccm.send_jobs j JOIN ccm.message_recipients mr ON mr.job_id = j.job_id
     WHERE NOT j.is_test AND coalesce(j.sent_at, j.created_at) >= (since::timestamp AT TIME ZONE 'UTC')
     GROUP BY 1, 2)
  INSERT INTO ccm.quality_daily AS q (org_id, day, sent, delivered, bounced, complained, failed, suppressed)
  SELECT org_id, day, sent, delivered, bounced, complained, failed, suppressed FROM agg
  ON CONFLICT (org_id, day) DO UPDATE
     SET sent = excluded.sent, delivered = excluded.delivered, bounced = excluded.bounced, complained = excluded.complained,
         failed = excluded.failed, suppressed = excluded.suppressed, updated_at = now()
   WHERE (q.sent, q.delivered, q.bounced, q.complained, q.failed, q.suppressed)
         IS DISTINCT FROM (excluded.sent, excluded.delivered, excluded.bounced, excluded.complained, excluded.failed, excluded.suppressed);
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

CREATE OR REPLACE FUNCTION ccm.q_rate(_n numeric, _d numeric) RETURNS numeric LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE WHEN coalesce(_d, 0) > 0 THEN round(coalesce(_n, 0) / _d, 6) END $f$;

-- Warnungen aus der Qualität der letzten 7 Tage (ab 50 Mails) und aktiven Notbremsen. -> Zahl gemeldeter Ereignisse
-- Beschwerden > 0,08 % warn (Resend-Grenze), >= 0,05 % info; Bounces >= 4 % warn, >= 2 % info; Notbremse error.
CREATE OR REPLACE FUNCTION ccm.ops_quality_alerts() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record; n int := 0;
BEGIN
  FOR r IN SELECT q.org_id, sum(q.sent)::numeric AS s, sum(q.bounced)::numeric AS b, sum(q.complained)::numeric AS c
             FROM ccm.quality_daily q WHERE q.day > (now() AT TIME ZONE 'UTC')::date - 7
            GROUP BY q.org_id HAVING sum(q.sent) >= 50 LOOP
    IF r.c / r.s > 0.0008 THEN PERFORM ccm.ops_event('quality', 'complaint_rate_high', r.org_id, 'warn'); n := n + 1;
    ELSIF r.c / r.s >= 0.0005 THEN PERFORM ccm.ops_event('quality', 'complaint_rate_elevated', r.org_id, 'info'); n := n + 1;
    END IF;
    IF r.b / r.s >= 0.04 THEN PERFORM ccm.ops_event('quality', 'bounce_rate_high', r.org_id, 'warn'); n := n + 1;
    ELSIF r.b / r.s >= 0.02 THEN PERFORM ccm.ops_event('quality', 'bounce_rate_elevated', r.org_id, 'info'); n := n + 1;
    END IF;
  END LOOP;
  FOR r IN SELECT l.org_id FROM ccm.org_limits l WHERE l.paused_reason IN ('bounce_rate','complaint_rate') LOOP
    PERFORM ccm.ops_event('quality', 'emergency_brake', r.org_id, 'error'); n := n + 1;
  END LOOP;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Übersichten (nur Betreiber; jede Abfrage wird protokolliert)
-- =====================================================================================================
-- Eine Zeile der Organisationsliste (intern)
CREATE OR REPLACE FUNCTION ccm.admin_org_row(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  WITH t AS (SELECT (now() AT TIME ZONE 'UTC')::date AS today),
  q AS (SELECT coalesce(sum(sent) FILTER (WHERE day > t.today - 7), 0) AS s7,
               coalesce(sum(bounced) FILTER (WHERE day > t.today - 7), 0) AS b7,
               coalesce(sum(complained) FILTER (WHERE day > t.today - 7), 0) AS c7,
               coalesce(sum(sent), 0) AS s30, coalesce(sum(bounced), 0) AS b30, coalesce(sum(complained), 0) AS c30
          FROM ccm.quality_daily, t WHERE org_id = _org AND day > t.today - 30)
  SELECT jsonb_build_object(
    'org_id', o.org_id, 'name', o.name, 'display_name', o.display_name, 'status', o.status, 'plan_id', o.plan_id,
    'sending_mode', o.sending_mode, 'marketing_enabled', o.marketing_enabled, 'inbox_enabled', o.inbox_enabled,
    'warmup_stage', l.warmup_stage, 'warmup_held', coalesce(l.warmup_held, false), 'warmup_reason', l.warmup_reason,
    'paused', o.status = 'paused' OR l.paused_reason IS NOT NULL,
    'paused_reason', coalesce(l.paused_reason, CASE WHEN o.status = 'paused' THEN 'operator' END),
    'paused_at', l.paused_at,
    'members', (SELECT count(*) FROM ccm.memberships m WHERE m.org_id = o.org_id AND m.status = 'active'),
    'contacts', (SELECT count(*) FROM ccm.contacts c WHERE c.org_id = o.org_id),
    'sends_today', coalesce(lim.used_today, 0), 'sends_month', coalesce(lim.used_month, 0),
    'daily_cap', lim.daily_cap, 'monthly_cap', lim.monthly_cap,
    'quality', jsonb_build_object('sent_7d', q.s7, 'bounce_rate_7d', ccm.q_rate(q.b7, q.s7), 'complaint_rate_7d', ccm.q_rate(q.c7, q.s7),
                                  'sent_30d', q.s30, 'bounce_rate_30d', ccm.q_rate(q.b30, q.s30),
                                  'complaint_rate_30d', ccm.q_rate(q.c30, q.s30)),
    'last_activity', greatest((SELECT max(u.at) FROM ccm.usage_ledger u WHERE u.org_id = o.org_id),
                              (SELECT max(s.last_seen) FROM ccm.sessions s WHERE s.org_id = o.org_id),
                              (SELECT max(us.last_login) FROM ccm.memberships m JOIN ccm.users us ON us.user_id = m.user_id
                                WHERE m.org_id = o.org_id)),
    'created_at', o.created_at)
    FROM ccm.orgs o LEFT JOIN ccm.org_limits l ON l.org_id = o.org_id
    LEFT JOIN LATERAL ccm.limits_of(o.org_id) lim ON true
    CROSS JOIN q
   WHERE o.org_id = _org $f$;

-- Organisationsliste mit Filtern; Seite nach org_id (_after), höchstens _limit + 1 Einträge (die API erkennt „mehr“)
CREATE OR REPLACE FUNCTION ccm.admin_orgs(_tok bytea, _q text, _status text, _mode text, _paused boolean, _plan text,
                                          _marketing boolean, _after text, _limit int, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb; n int := least(greatest(coalesce(_limit, 50), 1), 200);
BEGIN
  SELECT coalesce(jsonb_agg(ccm.admin_org_row(x.org_id) ORDER BY x.org_id), '[]'::jsonb) INTO out
    FROM (SELECT o.org_id FROM ccm.orgs o LEFT JOIN ccm.org_limits l ON l.org_id = o.org_id
           WHERE (_q IS NULL OR o.org_id ILIKE _q OR o.name ILIKE _q OR o.display_name ILIKE _q)
             AND (_status IS NULL OR o.status = _status)
             AND (_mode IS NULL OR o.sending_mode = _mode)
             AND (_paused IS NULL OR (o.status = 'paused' OR l.paused_reason IS NOT NULL) = _paused)
             AND (_plan IS NULL OR o.plan_id = _plan)
             AND (_marketing IS NULL OR o.marketing_enabled = _marketing)
             AND (_after IS NULL OR o.org_id > _after)
           ORDER BY o.org_id LIMIT n + 1) x;
  PERFORM ccm.op_log(op, 'view.orgs', NULL, NULL, NULL,
                     jsonb_build_object('filters', jsonb_strip_nulls(jsonb_build_object('status', _status, 'mode', _mode,
                       'paused', _paused, 'plan', _plan, 'marketing', _marketing, 'q', _q IS NOT NULL))), NULL, _ip);
  RETURN out;
END $f$;

-- Detail einer Organisation
CREATE OR REPLACE FUNCTION ccm.admin_org(_tok bytea, _org text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); o ccm.orgs; l ccm.org_limits; out jsonb;
        today date := (now() AT TIME ZONE 'UTC')::date;
BEGIN
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org;
  out := jsonb_build_object(
    'org', ccm.admin_org_row(_org),
    'settings', jsonb_build_object(
      'default_locale', o.default_locale, 'timezone', o.timezone, 'primary_color', o.primary_color,
      'legal_name', o.legal_name, 'legal_address', o.legal_address, 'legal_email', o.legal_email,
      'legal_website', o.legal_website, 'legal_register', o.legal_register, 'identity_org_id', o.identity_org_id,
      'billing_ref', o.billing_ref, 'live_approved_by', o.live_approved_by, 'live_approved_at', o.live_approved_at,
      'marketing_approved_by', o.marketing_approved_by, 'marketing_approved_at', o.marketing_approved_at,
      'has_logo', o.logo_png IS NOT NULL),
    'senders', coalesce((SELECT jsonb_agg(jsonb_build_object(
        'sender_id', s.sender_id, 'from_name', s.from_name, 'from_email', s.from_email, 'reply_to', s.reply_to,
        'domain', s.domain, 'domain_status', s.domain_status, 'is_default', s.is_default, 'has_api_key', s.api_key_enc IS NOT NULL,
        'last_check', (SELECT jsonb_build_object('spf', d.spf, 'dkim', d.dkim, 'dmarc', d.dmarc, 'source', d.source,
                                                 'checked_at', d.checked_at, 'checked_by', d.checked_by, 'note', d.note)
                         FROM ccm.domain_checks d WHERE d.sender_id = s.sender_id ORDER BY d.checked_at DESC LIMIT 1))
        ORDER BY s.is_default DESC, s.created_at) FROM ccm.sender_identities s WHERE s.org_id = _org), '[]'::jsonb),
    'limits', jsonb_build_object(
      'org', to_jsonb(l) - 'org_id',
      'effective', (SELECT to_jsonb(x) FROM ccm.limits_of(_org) x),
      'plan', (SELECT to_jsonb(p) - 'features' FROM ccm.plans p WHERE p.plan_id = o.plan_id)),
    'features', jsonb_build_object(
      'effective', coalesce(ccm.feature_flags(_org), '{}'::jsonb),
      'overrides', coalesce((SELECT jsonb_agg(jsonb_build_object('feature', f.feature, 'enabled', f.enabled, 'set_by', f.set_by,
                                                                 'reason', f.reason, 'set_at', f.set_at) ORDER BY f.feature)
                               FROM ccm.org_feature_overrides f WHERE f.org_id = _org), '[]'::jsonb)),
    'usage_series', (SELECT jsonb_agg(jsonb_build_object(
        'day', g.ts::date, 'sent', coalesce(q.sent, 0), 'delivered', coalesce(q.delivered, 0), 'bounced', coalesce(q.bounced, 0),
        'complained', coalesce(q.complained, 0), 'failed', coalesce(q.failed, 0), 'suppressed', coalesce(q.suppressed, 0),
        'billed', coalesce(u.n, 0)) ORDER BY g.ts)
        FROM generate_series((today - 29)::timestamp, today::timestamp, interval '1 day') g(ts)
        LEFT JOIN ccm.quality_daily q ON q.org_id = _org AND q.day = g.ts::date
        LEFT JOIN LATERAL (SELECT sum(x.quantity)::int AS n FROM ccm.usage_ledger x
                            WHERE x.org_id = _org AND x.kind = 'email_sent'
                              AND x.at >= (g.ts::timestamp AT TIME ZONE 'UTC') AND x.at < ((g.ts + interval '1 day') AT TIME ZONE 'UTC')) u ON true),
    'members', CASE WHEN op.role IN ('operator_admin','operator_support') THEN
        coalesce((SELECT jsonb_agg(jsonb_build_object('display_name', u.display_name, 'email', u.email_norm, 'role', m.role,
                                                      'status', CASE WHEN u.status = 'disabled' THEN 'disabled' ELSE m.status END,
                                                      'last_login', u.last_login) ORDER BY m.role, u.display_name)
                    FROM ccm.memberships m JOIN ccm.users u ON u.user_id = m.user_id WHERE m.org_id = _org), '[]'::jsonb)
      END,
    'members_by_role', (SELECT coalesce(jsonb_object_agg(r.role, r.n), '{}'::jsonb)
                          FROM (SELECT m.role, count(*) AS n FROM ccm.memberships m WHERE m.org_id = _org AND m.status = 'active'
                                GROUP BY m.role) r),
    'change_requests', coalesce((SELECT jsonb_agg(jsonb_build_object('request_id', c.request_id, 'kind', c.kind, 'status', c.status,
                                    'payload', c.payload, 'requested_at', c.requested_at, 'decided_by', c.decided_by,
                                    'decided_at', c.decided_at, 'decision_note', c.decision_note) ORDER BY c.requested_at DESC)
                                  FROM (SELECT * FROM ccm.change_requests WHERE org_id = _org ORDER BY requested_at DESC LIMIT 20) c),
                                '[]'::jsonb),
    'operator_actions', coalesce((SELECT jsonb_agg(jsonb_build_object('id', a.id, 'at', a.at, 'actor', coalesce(a.details->>'operator', a.actor_label),
                                     'action', a.action, 'reason', a.details->>'reason', 'details', a.details - 'reason' - 'operator' - 'org')
                                     ORDER BY a.id DESC)
                                   FROM (SELECT * FROM ccm.audit WHERE actor_label LIKE 'operator%'
                                           AND coalesce(details->>'org', org_id) = _org
                                           AND NOT coalesce((details->>'console')::boolean, false)
                                           AND action NOT LIKE 'admin.view.%'
                                         ORDER BY id DESC LIMIT 30) a), '[]'::jsonb),
    'ops_events', coalesce((SELECT jsonb_agg(to_jsonb(e) ORDER BY e.last_seen DESC)
                              FROM (SELECT * FROM ccm.ops_events WHERE org_id = _org ORDER BY last_seen DESC LIMIT 20) e), '[]'::jsonb));
  PERFORM ccm.op_log(op, 'view.org', _org, 'org', _org, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Absenderdomains über alle Organisationen
CREATE OR REPLACE FUNCTION ccm.admin_domains(_tok bytea, _status text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object(
      'sender_id', s.sender_id, 'org_id', s.org_id, 'org_display_name', o.display_name, 'org_status', o.status,
      'domain', s.domain, 'from_email', s.from_email, 'domain_status', s.domain_status, 'is_default', s.is_default,
      'provider', s.provider, 'provider_team', s.provider_team, 'created_at', s.created_at,
      'last_check', (SELECT jsonb_build_object('spf', d.spf, 'dkim', d.dkim, 'dmarc', d.dmarc, 'source', d.source,
                                               'checked_at', d.checked_at, 'checked_by', d.checked_by, 'note', d.note)
                       FROM ccm.domain_checks d WHERE d.sender_id = s.sender_id ORDER BY d.checked_at DESC LIMIT 1))
      ORDER BY s.domain, s.org_id), '[]'::jsonb) INTO out
    FROM ccm.sender_identities s JOIN ccm.orgs o ON o.org_id = s.org_id
   WHERE _status IS NULL OR s.domain_status = _status;
  PERFORM ccm.op_log(op, 'view.domains', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Tarife mit Zahl der Organisationen
CREATE OR REPLACE FUNCTION ccm.admin_plans(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(to_jsonb(p) || jsonb_build_object(
           'orgs', (SELECT count(*) FROM ccm.orgs o WHERE o.plan_id = p.plan_id AND o.status <> 'ended')) ORDER BY p.plan_id), '[]'::jsonb)
    INTO out FROM ccm.plans p;
  PERFORM ccm.op_log(op, 'view.plans', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_plan_history(_tok bytea, _plan text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.plans WHERE plan_id = _plan) THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT coalesce(jsonb_agg(jsonb_build_object('version', h.version, 'snapshot', h.snapshot, 'changed_by', h.changed_by,
                                               'reason', h.reason, 'changed_at', h.changed_at) ORDER BY h.version DESC), '[]'::jsonb)
    INTO out FROM ccm.plan_history h WHERE h.plan_id = _plan;
  PERFORM ccm.op_log(op, 'view.plan_history', NULL, 'plan', _plan, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Verbrauch gesamt
CREATE OR REPLACE FUNCTION ccm.admin_usage(_tok bytea, _days int, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb; nd int := least(greatest(coalesce(_days, 30), 1), 90);
        today date := (now() AT TIME ZONE 'UTC')::date;
        m0 timestamptz := date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
        d0 timestamptz := date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC';
BEGIN
  out := jsonb_build_object(
    'totals', jsonb_build_object(
      'orgs', (SELECT count(*) FROM ccm.orgs WHERE status <> 'ended'),
      'orgs_by_status', (SELECT coalesce(jsonb_object_agg(status, n), '{}'::jsonb) FROM (SELECT status, count(*) n FROM ccm.orgs GROUP BY 1) x),
      'orgs_by_mode', (SELECT coalesce(jsonb_object_agg(sending_mode, n), '{}'::jsonb)
                         FROM (SELECT sending_mode, count(*) n FROM ccm.orgs WHERE status <> 'ended' GROUP BY 1) x),
      'members', (SELECT count(*) FROM ccm.memberships WHERE status = 'active'),
      'contacts', (SELECT count(*) FROM ccm.contacts),
      'reserved_today', (SELECT coalesce(sum(quantity), 0) FROM ccm.usage_ledger WHERE at >= d0 AND kind IN ('email_reserved','email_released')),
      'reserved_month', (SELECT coalesce(sum(quantity), 0) FROM ccm.usage_ledger WHERE at >= m0 AND kind IN ('email_reserved','email_released')),
      'sent_month', (SELECT coalesce(sum(quantity), 0) FROM ccm.usage_ledger WHERE at >= m0 AND kind = 'email_sent'),
      'received_month', (SELECT coalesce(sum(quantity), 0) FROM ccm.usage_ledger WHERE at >= m0 AND kind = 'email_received')),
    'by_plan', (SELECT coalesce(jsonb_agg(jsonb_build_object('plan_id', p.plan_id, 'name', p.name, 'orgs', x.orgs, 'sent_month', x.sent)
                                          ORDER BY p.plan_id), '[]'::jsonb)
                  FROM ccm.plans p
                  CROSS JOIN LATERAL (SELECT count(DISTINCT o.org_id) AS orgs, coalesce(sum(u.quantity), 0) AS sent
                                        FROM ccm.orgs o LEFT JOIN ccm.usage_ledger u
                                          ON u.org_id = o.org_id AND u.at >= m0 AND u.kind = 'email_sent'
                                       WHERE o.plan_id = p.plan_id AND o.status <> 'ended') x),
    'series', (SELECT jsonb_agg(jsonb_build_object('day', g.ts::date, 'sent', coalesce(s.n, 0), 'received', coalesce(s.r, 0)) ORDER BY g.ts)
                 FROM generate_series((today - (nd - 1))::timestamp, today::timestamp, interval '1 day') g(ts)
                 LEFT JOIN LATERAL (SELECT sum(u.quantity) FILTER (WHERE u.kind = 'email_sent') AS n,
                                           sum(u.quantity) FILTER (WHERE u.kind = 'email_received') AS r
                                      FROM ccm.usage_ledger u
                                     WHERE u.at >= (g.ts::timestamp AT TIME ZONE 'UTC') AND u.at < ((g.ts + interval '1 day') AT TIME ZONE 'UTC')) s ON true),
    'top_orgs', (SELECT coalesce(jsonb_agg(t ORDER BY (t->>'used_month')::int DESC), '[]'::jsonb) FROM (
                   SELECT jsonb_build_object('org_id', o.org_id, 'display_name', o.display_name, 'used_month', lim.used_month,
                                             'monthly_cap', lim.monthly_cap, 'used_today', lim.used_today, 'daily_cap', lim.daily_cap,
                                             'month_ratio', ccm.q_rate(lim.used_month, lim.monthly_cap)) AS t
                     FROM ccm.orgs o CROSS JOIN LATERAL ccm.limits_of(o.org_id) lim
                    WHERE o.status <> 'ended' ORDER BY lim.used_month DESC LIMIT 20) z));
  PERFORM ccm.op_log(op, 'view.usage', NULL, NULL, NULL, jsonb_build_object('days', nd), NULL, _ip);
  RETURN out;
END $f$;

-- Zustellqualität aller Organisationen
CREATE OR REPLACE FUNCTION ccm.admin_quality(_tok bytea, _days int, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb; nd int := least(greatest(coalesce(_days, 30), 1), 90);
        today date := (now() AT TIME ZONE 'UTC')::date;
BEGIN
  out := jsonb_build_object(
    'days', nd,
    'thresholds', jsonb_build_object('bounce_warn', 0.02, 'bounce_brake', 0.04, 'complaint_warn', 0.0005, 'complaint_brake', 0.0008,
                                     'min_sample', 50),
    'series', (SELECT jsonb_agg(jsonb_build_object('day', g.ts::date, 'sent', coalesce(s.sent, 0), 'delivered', coalesce(s.delivered, 0),
                                                   'bounced', coalesce(s.bounced, 0), 'complained', coalesce(s.complained, 0),
                                                   'failed', coalesce(s.failed, 0), 'suppressed', coalesce(s.suppressed, 0),
                                                   'bounce_rate', ccm.q_rate(s.bounced, s.sent), 'complaint_rate', ccm.q_rate(s.complained, s.sent))
                                ORDER BY g.ts)
                 FROM generate_series((today - (nd - 1))::timestamp, today::timestamp, interval '1 day') g(ts)
                 LEFT JOIN LATERAL (SELECT sum(q.sent) sent, sum(q.delivered) delivered, sum(q.bounced) bounced,
                                           sum(q.complained) complained, sum(q.failed) failed, sum(q.suppressed) suppressed
                                      FROM ccm.quality_daily q WHERE q.day = g.ts::date) s ON true),
    'by_org', (SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', x.org_id, 'display_name', o.display_name, 'sent', x.sent,
                                                            'delivered', x.delivered, 'bounced', x.bounced, 'complained', x.complained,
                                                            'failed', x.failed, 'suppressed', x.suppressed,
                                                            'delivery_rate', ccm.q_rate(x.delivered, x.sent),
                                                            'bounce_rate', ccm.q_rate(x.bounced, x.sent),
                                                            'complaint_rate', ccm.q_rate(x.complained, x.sent))
                                         ORDER BY ccm.q_rate(x.complained, x.sent) DESC NULLS LAST, x.sent DESC), '[]'::jsonb)
                 FROM (SELECT q.org_id, sum(q.sent) sent, sum(q.delivered) delivered, sum(q.bounced) bounced, sum(q.complained) complained,
                              sum(q.failed) failed, sum(q.suppressed) suppressed
                         FROM ccm.quality_daily q WHERE q.day > today - nd GROUP BY q.org_id) x
                 JOIN ccm.orgs o ON o.org_id = x.org_id),
    'updated_at', (SELECT max(updated_at) FROM ccm.quality_daily));
  PERFORM ccm.op_log(op, 'view.quality', NULL, NULL, NULL, jsonb_build_object('days', nd), NULL, _ip);
  RETURN out;
END $f$;

-- Technische Fehler (ops_events), neueste zuerst; Seite über _before (id)
CREATE OR REPLACE FUNCTION ccm.admin_errors(_tok bytea, _days int, _level text, _component text, _org text, _before bigint,
                                            _limit int, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); nd int := least(greatest(coalesce(_days, 7), 1), 90);
        n int := least(greatest(coalesce(_limit, 50), 1), 200); out jsonb;
        since date := (now() AT TIME ZONE 'UTC')::date - (nd - 1);
BEGIN
  out := jsonb_build_object(
    'items', (SELECT coalesce(jsonb_agg(to_jsonb(e) ORDER BY e.id DESC), '[]'::jsonb) FROM (
                SELECT * FROM ccm.ops_events
                 WHERE day >= since AND (_level IS NULL OR level = _level) AND (_component IS NULL OR component = _component)
                   AND (_org IS NULL OR org_id = _org) AND (_before IS NULL OR id < _before)
                 ORDER BY id DESC LIMIT n + 1) e),
    'summary', (SELECT coalesce(jsonb_agg(jsonb_build_object('component', s.component, 'level', s.level, 'events', s.events,
                                                             'occurrences', s.occ) ORDER BY s.occ DESC), '[]'::jsonb)
                  FROM (SELECT component, level, count(*) AS events, sum(count) AS occ FROM ccm.ops_events
                         WHERE day >= since GROUP BY 1, 2) s));
  PERFORM ccm.op_log(op, 'view.errors', _org, NULL, NULL, jsonb_build_object('days', nd), NULL, _ip);
  RETURN out;
END $f$;

-- Missbrauchsschutz: Auffälligkeiten
CREATE OR REPLACE FUNCTION ccm.admin_abuse(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb; today date := (now() AT TIME ZONE 'UTC')::date;
BEGIN
  out := jsonb_build_object(
    -- 7 Tage ab 50 Mails: Bounces >= 2 % oder Beschwerden >= 0,05 % (Aufwärmgrenzen); Monatsverbrauch >= 90 %
    'over_thresholds', (SELECT coalesce(jsonb_agg(z ORDER BY z->>'org_id'), '[]'::jsonb) FROM (
        SELECT jsonb_build_object('org_id', o.org_id, 'display_name', o.display_name, 'sent_7d', q.s,
                                  'bounce_rate_7d', ccm.q_rate(q.b, q.s), 'complaint_rate_7d', ccm.q_rate(q.c, q.s),
                                  'month_ratio', ccm.q_rate(lim.used_month, lim.monthly_cap),
                                  'reasons', to_jsonb(array_remove(ARRAY[
                                     CASE WHEN q.s >= 50 AND ccm.q_rate(q.b, q.s) >= 0.02 THEN 'bounce_rate' END,
                                     CASE WHEN q.s >= 50 AND ccm.q_rate(q.c, q.s) >= 0.0005 THEN 'complaint_rate' END,
                                     CASE WHEN ccm.q_rate(lim.used_month, lim.monthly_cap) >= 0.9 THEN 'monthly_usage' END],
                                     NULL))) AS z
          FROM ccm.orgs o
          CROSS JOIN LATERAL (SELECT coalesce(sum(sent), 0)::numeric s, coalesce(sum(bounced), 0)::numeric b,
                                     coalesce(sum(complained), 0)::numeric c
                                FROM ccm.quality_daily WHERE org_id = o.org_id AND day > today - 7) q
          LEFT JOIN LATERAL ccm.limits_of(o.org_id) lim ON true
         WHERE o.status <> 'ended'
           AND ((q.s >= 50 AND (ccm.q_rate(q.b, q.s) >= 0.02 OR ccm.q_rate(q.c, q.s) >= 0.0005))
                OR ccm.q_rate(lim.used_month, lim.monthly_cap) >= 0.9)) y),
    'emergency_brakes', (SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', l.org_id, 'display_name', o.display_name,
                                                                      'paused_reason', l.paused_reason, 'paused_at', l.paused_at)
                                                   ORDER BY l.paused_at DESC), '[]'::jsonb)
                           FROM ccm.org_limits l JOIN ccm.orgs o ON o.org_id = l.org_id
                          WHERE l.paused_reason IN ('bounce_rate','complaint_rate')),
    -- Abgewiesene/gescheiterte Sendungen 7 Tage: Job-Status und Fehlercode (nur codeartige Texte, sonst 'other')
    'rejected_sends', (SELECT coalesce(jsonb_agg(jsonb_build_object('status', r.status, 'reason', r.reason, 'count', r.n)
                                                 ORDER BY r.n DESC), '[]'::jsonb) FROM (
        SELECT j.status, CASE WHEN j.last_error ~ '^[a-z0-9_.:-]{1,60}$' THEN j.last_error ELSE 'other' END AS reason, count(*) AS n
          FROM ccm.send_jobs j WHERE j.created_at > now() - interval '7 days' AND j.status IN ('failed','suppressed','unknown','cancelled')
         GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 30) r),
    'rejected_by_api', (SELECT coalesce(jsonb_agg(jsonb_build_object('code', e.code, 'org_id', e.org_id, 'count', e.n)
                                                  ORDER BY e.n DESC), '[]'::jsonb) FROM (
        SELECT code, org_id, sum(count) AS n FROM ccm.ops_events
         WHERE day > today - 7 AND (code LIKE 'send_rejected%' OR code LIKE 'send_blocked%')
         GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 50) e),
    -- Spitzen: Abmeldungen/Beschwerden der letzten 24 h gegen den Tagesschnitt der 30 Tage davor
    'unsubscribe_spikes', (SELECT coalesce(jsonb_agg(z ORDER BY (z->>'last_24h')::int DESC), '[]'::jsonb) FROM (
        SELECT jsonb_build_object('org_id', s.org_id, 'last_24h', s.d1, 'avg_daily_30d', round(s.d30 / 30.0, 2)) AS z
          FROM (SELECT org_id, count(*) FILTER (WHERE at > now() - interval '1 day') AS d1,
                       count(*) FILTER (WHERE at <= now() - interval '1 day') AS d30
                  FROM ccm.suppressions WHERE reason = 'unsubscribed' AND at > now() - interval '31 days' GROUP BY org_id) s
         WHERE s.d1 >= 20 AND s.d1 > 3 * (s.d30 / 30.0)) y),
    'complaint_spikes', (SELECT coalesce(jsonb_agg(z ORDER BY (z->>'last_24h')::int DESC), '[]'::jsonb) FROM (
        SELECT jsonb_build_object('org_id', s.org_id, 'last_24h', s.d1, 'avg_daily_30d', round(s.d30 / 30.0, 2)) AS z
          FROM (SELECT org_id, count(*) FILTER (WHERE at > now() - interval '1 day') AS d1,
                       count(*) FILTER (WHERE at <= now() - interval '1 day') AS d30
                  FROM ccm.suppressions WHERE reason = 'complaint' AND at > now() - interval '31 days' GROUP BY org_id) s
         WHERE s.d1 >= 3 AND s.d1 > 3 * (s.d30 / 30.0)) y),
    -- Große Importe 7 Tage: ab 1000 Zeilen oder ab der Hälfte der Kontaktgrenze des Tarifs
    'large_imports', (SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', i.org_id, 'import_id', i.import_id, 'row_count', i.row_count,
                                                                   'status', i.status, 'created_at', i.created_at,
                                                                   'max_contacts', p.max_contacts) ORDER BY i.row_count DESC), '[]'::jsonb)
                        FROM ccm.imports i JOIN ccm.orgs o ON o.org_id = i.org_id JOIN ccm.plans p ON p.plan_id = o.plan_id
                       WHERE i.created_at > now() - interval '7 days'
                         AND i.row_count >= least(1000, greatest(coalesce(p.max_contacts / 2, 1000), 50))),
    'rate_limit_hits', (SELECT coalesce(jsonb_agg(jsonb_build_object('code', e.code, 'org_id', e.org_id, 'count', e.n)
                                                  ORDER BY e.n DESC), '[]'::jsonb) FROM (
        SELECT code, org_id, sum(count) AS n FROM ccm.ops_events
         WHERE day > today - 7 AND (code LIKE 'rate_limited%' OR code LIKE 'limit_reached%')
         GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 50) e));
  PERFORM ccm.op_log(op, 'view.abuse', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Änderungsanträge aller Organisationen
CREATE OR REPLACE FUNCTION ccm.admin_change_requests(_tok bytea, _status text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('request_id', c.request_id, 'org_id', c.org_id, 'org_display_name', o.display_name,
                                               'kind', c.kind, 'status', c.status, 'payload', c.payload, 'requested_at', c.requested_at,
                                               'decided_by', c.decided_by, 'decided_at', c.decided_at, 'decision_note', c.decision_note)
                            ORDER BY (c.status = 'pending') DESC, c.requested_at DESC), '[]'::jsonb) INTO out
    FROM (SELECT * FROM ccm.change_requests WHERE _status IS NULL OR status = _status ORDER BY requested_at DESC LIMIT 200) c
    JOIN ccm.orgs o ON o.org_id = c.org_id;
  PERFORM ccm.op_log(op, 'view.change_requests', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Protokoll der Betreiberhandlungen (Konsole und Skripte)
CREATE OR REPLACE FUNCTION ccm.admin_audit(_tok bytea, _org text, _before bigint, _limit int, _views boolean, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb; n int := least(greatest(coalesce(_limit, 50), 1), 200);
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'at', a.at, 'actor', coalesce(a.details->>'operator', a.actor_label),
                                               'org_id', coalesce(a.details->>'org', a.org_id), 'action', a.action,
                                               'target_type', a.target_type, 'target_id', a.target_id, 'reason', a.details->>'reason',
                                               'details', a.details - 'reason' - 'operator' - 'org') ORDER BY a.id DESC), '[]'::jsonb)
    INTO out
    FROM (SELECT * FROM ccm.audit
           WHERE actor_label LIKE 'operator%' AND NOT coalesce((details->>'console')::boolean, false)
             AND (_org IS NULL OR coalesce(details->>'org', org_id) = _org)
             AND (coalesce(_views, false) OR action NOT LIKE 'admin.view.%')
             AND (_before IS NULL OR id < _before)
           ORDER BY id DESC LIMIT n + 1) a;
  PERFORM ccm.op_log(op, 'view.audit', _org, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- =====================================================================================================
-- Betreiberaktionen (nur operator_admin, Pflichtgrund, protokolliert)
-- =====================================================================================================
-- _action: pause | resume | sending_mode {mode, approved_by?, confirm?} | warmup_stage {stage} | plan {plan_id}
--          | limits {contract_daily_cap|monthly_cap_override (Zahl|null), max_conversation_recipients, max_individual_recipients,
--                    owner_review_threshold, per_user_hourly_sends, max_attachment_bytes}
--          | marketing {enabled, approved_by?, confirm?} | feature {feature, enabled: true|false|null} | revoke_sessions {confirm}
-- Bestätigungen: live → confirm = 'LIVE <org_id>'; Marketing an → 'MARKETING <org_id>'; Sitzungen beenden → '<org_id>'.
CREATE OR REPLACE FUNCTION ccm.admin_org_action(_tok bytea, _org text, _action text, _p jsonb, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason');
        o ccm.orgs; l ccm.org_limits; p jsonb := coalesce(_p, '{}'::jsonb); res jsonb := '{}'::jsonb; pub jsonb;
        v text; who text; n int; k text; pl ccm.plans; cnt bigint;
        lim_keys text[] := ARRAY['contract_daily_cap','monthly_cap_override','max_conversation_recipients','max_individual_recipients',
                                 'owner_review_threshold','per_user_hourly_sends','max_attachment_bytes'];
BEGIN
  IF coalesce(jsonb_typeof(p), '') <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;
  IF o.status = 'ended' AND _action <> 'revoke_sessions' THEN PERFORM ccm.fail('org_ended'); END IF;
  PERFORM set_config('ccm.actor', 'operator:' || op.display_name, true);
  pub := '{}'::jsonb;

  IF _action = 'pause' THEN
    UPDATE ccm.orgs SET status = 'paused' WHERE org_id = _org AND status IN ('active','onboarding');
    UPDATE ccm.org_limits SET paused_reason = 'operator', paused_at = now() WHERE org_id = _org AND paused_reason IS NULL;
    res := jsonb_build_object('previous_status', o.status, 'previous_paused_reason', l.paused_reason);

  ELSIF _action = 'resume' THEN
    UPDATE ccm.orgs SET status = 'active' WHERE org_id = _org AND status = 'paused';
    UPDATE ccm.org_limits SET paused_reason = NULL, paused_at = NULL WHERE org_id = _org;
    res := jsonb_build_object('previous_status', o.status, 'cleared_paused_reason', l.paused_reason);

  ELSIF _action = 'sending_mode' THEN
    v := p->>'mode';
    IF v IS NULL OR v NOT IN ('locked','internal_only','live') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"mode": "invalid"}}');
    END IF;
    IF v = 'live' THEN
      who := ccm.op_text(p->>'approved_by', 2, 120, 'approved_by');
      IF p->>'confirm' IS DISTINCT FROM 'LIVE ' || _org THEN
        PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'LIVE ' || _org));
      END IF;
      IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities WHERE org_id = _org AND is_default AND domain_status = 'verified') THEN
        PERFORM ccm.fail('sender_unverified');
      END IF;
      UPDATE ccm.orgs SET sending_mode = 'live', live_approved_by = who, live_approved_at = now() WHERE org_id = _org;
    ELSE
      UPDATE ccm.orgs SET sending_mode = v WHERE org_id = _org;
    END IF;
    res := jsonb_build_object('previous', o.sending_mode, 'mode', v, 'approved_by', who);
    pub := jsonb_build_object('mode', v);

  ELSIF _action = 'warmup_stage' THEN
    IF coalesce(jsonb_typeof(p->'stage'), '') <> 'number' OR (p->>'stage') !~ '^\d{1,4}$'
       OR NOT EXISTS (SELECT 1 FROM ccm.warmup_stages WHERE stage = (p->>'stage')::int) THEN
      PERFORM ccm.fail('invalid', '{"fields": {"stage": "invalid"}}');
    END IF;
    UPDATE ccm.org_limits SET warmup_stage = (p->>'stage')::int, warmup_held = false, warmup_reason = 'operator',
           warmup_reviewed_at = now() WHERE org_id = _org;
    res := jsonb_build_object('previous', l.warmup_stage, 'stage', (p->>'stage')::int);
    pub := jsonb_build_object('stage', (p->>'stage')::int);

  ELSIF _action = 'plan' THEN
    SELECT * INTO pl FROM ccm.plans WHERE plan_id = p->>'plan_id';
    IF NOT FOUND OR NOT pl.active THEN PERFORM ccm.fail('invalid', '{"fields": {"plan_id": "invalid"}}'); END IF;
    UPDATE ccm.orgs SET plan_id = pl.plan_id WHERE org_id = _org;
    -- Hinweise, falls die Organisation schon über den Grenzen des neuen Tarifs liegt (nichts wird gelöscht)
    res := jsonb_build_object('previous', o.plan_id, 'plan_id', pl.plan_id, 'plan_version', pl.version, 'warnings', to_jsonb(array_remove(ARRAY[
             CASE WHEN pl.max_members IS NOT NULL AND (SELECT count(*) FROM ccm.memberships WHERE org_id = _org AND status = 'active') > pl.max_members
                  THEN 'members_over_limit' END,
             CASE WHEN pl.max_contacts IS NOT NULL AND (SELECT count(*) FROM ccm.contacts WHERE org_id = _org) > pl.max_contacts
                  THEN 'contacts_over_limit' END,
             CASE WHEN pl.storage_bytes IS NOT NULL AND (SELECT coalesce(sum(size), 0) FROM ccm.attachments WHERE org_id = _org) > pl.storage_bytes
                  THEN 'storage_over_limit' END], NULL)));
    pub := jsonb_build_object('plan_id', pl.plan_id);

  ELSIF _action = 'limits' THEN
    IF p = '{}'::jsonb OR EXISTS (SELECT 1 FROM jsonb_object_keys(p) x WHERE x <> ALL (lim_keys)) THEN
      PERFORM ccm.fail('invalid', '{"fields": {"limits": "invalid"}}');
    END IF;
    FOREACH k IN ARRAY lim_keys LOOP
      CONTINUE WHEN NOT p ? k;
      IF jsonb_typeof(p->k) = 'null' AND k IN ('contract_daily_cap','monthly_cap_override') THEN
        EXECUTE format('UPDATE ccm.org_limits SET %I = NULL WHERE org_id = $1', k) USING _org;
      ELSIF jsonb_typeof(p->k) = 'number' AND (p->>k) ~ '^\d{1,10}$' AND (p->>k)::bigint <= 2147483647 THEN
        EXECUTE format('UPDATE ccm.org_limits SET %I = $1 WHERE org_id = $2', k) USING (p->>k)::int, _org;
      ELSE
        PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object(k, 'invalid')));
      END IF;
    END LOOP;
    res := jsonb_build_object('previous', (SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each(to_jsonb(l)) e WHERE e.key = ANY (lim_keys)),
                              'limits', (SELECT jsonb_object_agg(e.key, e.value) FROM ccm.org_limits x, jsonb_each(to_jsonb(x)) e
                                          WHERE x.org_id = _org AND e.key = ANY (lim_keys)));
    pub := jsonb_build_object('limits', p);

  ELSIF _action = 'marketing' THEN
    IF coalesce(jsonb_typeof(p->'enabled'), '') <> 'boolean' THEN PERFORM ccm.fail('invalid', '{"fields": {"enabled": "invalid"}}'); END IF;
    IF (p->>'enabled')::boolean THEN
      who := ccm.op_text(p->>'approved_by', 2, 120, 'approved_by');
      IF p->>'confirm' IS DISTINCT FROM 'MARKETING ' || _org THEN
        PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'MARKETING ' || _org));
      END IF;
      UPDATE ccm.orgs SET marketing_enabled = true, marketing_approved_by = who, marketing_approved_at = now() WHERE org_id = _org;
    ELSE
      UPDATE ccm.orgs SET marketing_enabled = false, marketing_approved_by = NULL, marketing_approved_at = NULL WHERE org_id = _org;
    END IF;
    res := jsonb_build_object('previous', o.marketing_enabled, 'enabled', (p->>'enabled')::boolean, 'approved_by', who,
                              'legal_complete', o.legal_name IS NOT NULL AND o.legal_address IS NOT NULL);
    pub := jsonb_build_object('enabled', (p->>'enabled')::boolean);

  ELSIF _action = 'feature' THEN
    k := p->>'feature';
    IF k IS NULL OR k !~ '^[a-z][a-z0-9_]{1,39}$' THEN PERFORM ccm.fail('invalid', '{"fields": {"feature": "invalid"}}'); END IF;
    IF jsonb_typeof(p->'enabled') = 'boolean' THEN
      INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by, reason)
      VALUES (_org, k, (p->>'enabled')::boolean, 'operator:' || op.display_name, rsn)
      ON CONFLICT (org_id, feature) DO UPDATE SET enabled = excluded.enabled, set_by = excluded.set_by, reason = excluded.reason,
                                                   set_at = now();
    ELSIF p ? 'enabled' AND jsonb_typeof(p->'enabled') = 'null' THEN
      DELETE FROM ccm.org_feature_overrides WHERE org_id = _org AND feature = k;
    ELSE
      PERFORM ccm.fail('invalid', '{"fields": {"enabled": "invalid"}}');
    END IF;
    res := jsonb_build_object('feature', k, 'override', p->'enabled', 'effective', coalesce((ccm.feature_flags(_org)->>k)::boolean, false));
    pub := jsonb_build_object('feature', k, 'override', p->'enabled');

  ELSIF _action = 'revoke_sessions' THEN
    IF p->>'confirm' IS DISTINCT FROM _org THEN PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', _org)); END IF;
    DELETE FROM ccm.sessions WHERE org_id = _org AND token_hash <> _tok;   -- eigene Sitzung des Betreibers bleibt
    GET DIAGNOSTICS n = ROW_COUNT;
    res := jsonb_build_object('sessions_revoked', n);
    pub := res;

  ELSE
    PERFORM ccm.fail('invalid', '{"fields": {"action": "invalid"}}');
  END IF;

  PERFORM ccm.op_log(op, 'org.' || _action, _org, 'org', _org,
                     jsonb_build_object('reason', rsn, 'params', p - 'confirm', 'result', res), pub, _ip);
  RETURN jsonb_build_object('action', _action, 'result', res, 'org', ccm.admin_org_row(_org));
END $f$;

-- Absenderdomain als verifiziert markieren (nach grüner Prüfung im Resend-Team)
CREATE OR REPLACE FUNCTION ccm.admin_domain_verify(_tok bytea, _sender uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); s ccm.sender_identities;
BEGIN
  SELECT * INTO s FROM ccm.sender_identities WHERE sender_id = _sender FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  UPDATE ccm.sender_identities SET domain_status = 'verified' WHERE sender_id = _sender;
  PERFORM ccm.op_log(op, 'domain.verified', s.org_id, 'sender', _sender::text,
                     jsonb_build_object('reason', rsn, 'domain', s.domain, 'previous', s.domain_status),
                     jsonb_build_object('domain', s.domain), _ip);
  RETURN jsonb_build_object('sender_id', _sender, 'org_id', s.org_id, 'domain', s.domain, 'domain_status', 'verified',
                            'previous', s.domain_status);
END $f$;

-- Ergebnis einer DNS-Prüfung festhalten (manuell, Skript oder Provider)
CREATE OR REPLACE FUNCTION ccm.admin_domain_check(_tok bytea, _sender uuid, _spf text, _dkim text, _dmarc text, _source text,
                                                  _note text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); s ccm.sender_identities; id bigint;
BEGIN
  SELECT * INTO s FROM ccm.sender_identities WHERE sender_id = _sender;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _note IS NOT NULL THEN PERFORM ccm.op_text(_note, 0, 300, 'note'); END IF;
  INSERT INTO ccm.domain_checks(org_id, sender_id, domain, spf, dkim, dmarc, source, note, checked_by)
  VALUES (s.org_id, _sender, s.domain, _spf, _dkim, _dmarc, coalesce(_source, 'manual'), nullif(btrim(_note), ''),
          'operator:' || op.display_name)
  RETURNING check_id INTO id;
  PERFORM ccm.op_log(op, 'domain.checked', s.org_id, 'sender', _sender::text,
                     jsonb_build_object('domain', s.domain, 'spf', _spf, 'dkim', _dkim, 'dmarc', _dmarc, 'source', coalesce(_source, 'manual')),
                     NULL, _ip);
  RETURN jsonb_build_object('check_id', id, 'sender_id', _sender, 'domain', s.domain, 'spf', _spf, 'dkim', _dkim, 'dmarc', _dmarc);
END $f$;

-- Änderungsantrag entscheiden (nutzt die Betreiberfunktionen aus 040). org_deletion verlangt confirm = 'END <org_id>'.
CREATE OR REPLACE FUNCTION ccm.admin_change_request_decide(_tok bytea, _id uuid, _decision text, _reason text, _confirm text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); r ccm.change_requests; out jsonb;
BEGIN
  SELECT * INTO r FROM ccm.change_requests WHERE request_id = _id;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _decision = 'apply' THEN
    IF r.kind = 'org_deletion' AND _confirm IS DISTINCT FROM 'END ' || r.org_id THEN
      PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'END ' || r.org_id));
    END IF;
    out := ccm.change_request_apply(_id, 'operator:' || op.display_name, rsn);
  ELSIF _decision = 'reject' THEN
    out := ccm.change_request_reject(_id, 'operator:' || op.display_name, rsn);
  ELSE
    PERFORM ccm.fail('invalid', '{"fields": {"decision": "invalid"}}');
  END IF;
  PERFORM ccm.op_log(op, 'change_request.' || _decision, r.org_id, 'change_request', _id::text,
                     jsonb_build_object('reason', rsn, 'kind', r.kind), NULL, _ip);
  RETURN out;
END $f$;

-- Tarif anlegen oder ändern (neue Version über Trigger). _d: name, active, monthly_cap, daily_cap, max_members, max_contacts,
-- storage_bytes, features (Objekt aus booleschen Werten), price_ref (RyhPay-Produkt/Preis-ID, opak). Fehlende Schlüssel:
-- beim Ändern unverändert, beim Anlegen Standard (name und monthly_cap Pflicht).
CREATE OR REPLACE FUNCTION ccm.admin_plan_put(_tok bytea, _plan text, _d jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); d jsonb := coalesce(_d, '{}');
        cur ccm.plans; created boolean := false; errs jsonb := '{}'; k text; out ccm.plans;
BEGIN
  IF _plan IS NULL OR _plan !~ '^[a-z][a-z0-9_-]{1,39}$' THEN PERFORM ccm.fail('invalid', '{"fields": {"plan_id": "invalid"}}'); END IF;
  IF coalesce(jsonb_typeof(d), '') <> 'object' THEN PERFORM ccm.fail('invalid'); END IF;
  FOR k IN SELECT x FROM jsonb_object_keys(d) x LOOP
    IF k NOT IN ('name','active','monthly_cap','daily_cap','max_members','max_contacts','storage_bytes','features','price_ref') THEN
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
    INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, active, daily_cap, max_members, max_contacts, storage_bytes, price_ref)
    VALUES (_plan, btrim(d->>'name'), (d->>'monthly_cap')::int, coalesce(d->'features', '{}'::jsonb),
            coalesce((d->>'active')::boolean, true), (d->>'daily_cap')::int, (d->>'max_members')::int, (d->>'max_contacts')::int,
            (d->>'storage_bytes')::bigint, d->>'price_ref')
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
      price_ref = CASE WHEN d ? 'price_ref' THEN d->>'price_ref' ELSE price_ref END
     WHERE plan_id = _plan RETURNING * INTO out;
  END IF;
  IF created OR out.version <> cur.version THEN
    PERFORM ccm.op_log(op, CASE WHEN created THEN 'plan.created' ELSE 'plan.updated' END, NULL, 'plan', _plan,
                       jsonb_build_object('reason', rsn, 'version', out.version, 'changes', d), NULL, _ip);
  END IF;
  RETURN to_jsonb(out) || jsonb_build_object('created', created, 'changed', created OR out.version <> cur.version,
                                             'orgs', (SELECT count(*) FROM ccm.orgs o WHERE o.plan_id = _plan AND o.status <> 'ended'));
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION
  ccm.session_set_mfa(bytea, text[]), ccm.operator_resolve(bytea), ccm.op_auth(bytea, boolean), ccm.op_text(text, int, int, text),
  ccm.op_log(ccm.operators, text, text, text, text, jsonb, jsonb, inet), ccm.plans_version(), ccm.plans_history(),
  ccm.level_rank(text), ccm.ops_event(text, text, text, text), ccm.usage_raw(text, timestamptz), ccm.limits_of(text),
  ccm.effective_limits(text), ccm.feature_flags(text), ccm.org_features(text), ccm.org_feature(text, text),
  ccm.quality_aggregate(int), ccm.q_rate(numeric, numeric), ccm.ops_quality_alerts(), ccm.admin_org_row(text),
  ccm.admin_orgs(bytea, text, text, text, boolean, text, boolean, text, int, inet), ccm.admin_org(bytea, text, inet),
  ccm.admin_domains(bytea, text, inet), ccm.admin_plans(bytea, inet), ccm.admin_plan_history(bytea, text, inet),
  ccm.admin_usage(bytea, int, inet), ccm.admin_quality(bytea, int, inet),
  ccm.admin_errors(bytea, int, text, text, text, bigint, int, inet), ccm.admin_abuse(bytea, inet),
  ccm.admin_change_requests(bytea, text, inet), ccm.admin_audit(bytea, text, bigint, int, boolean, inet),
  ccm.admin_org_action(bytea, text, text, jsonb, text, inet), ccm.admin_domain_verify(bytea, uuid, text, inet),
  ccm.admin_domain_check(bytea, uuid, text, text, text, text, text, inet),
  ccm.admin_change_request_decide(bytea, uuid, text, text, text, inet), ccm.admin_plan_put(bytea, text, jsonb, text, inet)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  ccm.session_set_mfa(bytea, text[]), ccm.operator_resolve(bytea), ccm.ops_event(text, text, text, text),
  ccm.effective_limits(text), ccm.org_features(text), ccm.org_feature(text, text),
  ccm.admin_orgs(bytea, text, text, text, boolean, text, boolean, text, int, inet), ccm.admin_org(bytea, text, inet),
  ccm.admin_domains(bytea, text, inet), ccm.admin_plans(bytea, inet), ccm.admin_plan_history(bytea, text, inet),
  ccm.admin_usage(bytea, int, inet), ccm.admin_quality(bytea, int, inet),
  ccm.admin_errors(bytea, int, text, text, text, bigint, int, inet), ccm.admin_abuse(bytea, inet),
  ccm.admin_change_requests(bytea, text, inet), ccm.admin_audit(bytea, text, bigint, int, boolean, inet),
  ccm.admin_org_action(bytea, text, text, jsonb, text, inet), ccm.admin_domain_verify(bytea, uuid, text, inet),
  ccm.admin_domain_check(bytea, uuid, text, text, text, text, text, inet),
  ccm.admin_change_request_decide(bytea, uuid, text, text, text, inet), ccm.admin_plan_put(bytea, text, jsonb, text, inet)
TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.ops_event(text, text, text, text), ccm.effective_limits(text), ccm.org_features(text),
  ccm.org_feature(text, text), ccm.quality_aggregate(int), ccm.ops_quality_alerts()
TO ccm_worker;
RESET ROLE;
