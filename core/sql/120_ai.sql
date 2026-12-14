-- RyhCC Mail – Strang KI-Funktionen (optional). Vertrag: api/fragments/ai.yaml, Grundsätze: docs/KI-DATENSCHUTZ.md.
--
-- Grundsätze
-- - Standardmäßig aus: ohne Zeile in ccm.ai_settings (oder enabled = false) gibt es keine KI-Aufrufe.
--   Einschalten nur durch den Inhaber (Recht ai.settings) mit Bestätigung der KI-Auftragsverarbeitung (Version des Textes).
-- - Der Betreiber schaltet global ab (Umgebung CCM_AI_ENABLED, außerhalb der DB) und je Tarif (ccm.org_feature(_org,'ai')
--   aus dem Betreiber-Strang 090; fehlt die Funktion, gilt der Tarif als NICHT freigeschaltet).
-- - Inhalte werden nie gespeichert: ccm.ai_usage enthält nur Zähler (Aufrufe, Token) je Monat und Funktion.
-- - Protokoll (ccm.audit) nur Funktion, Token-Zahlen, Ergebnis – nie Eingaben oder Ausgaben.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte: ai.use (owner/admin/sender), ai.settings (nur owner)
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['ai.use','ai.settings']),
  ('admin',  ARRAY['ai.use']),
  ('sender', ARRAY['ai.use'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Einstellungen je Organisation
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ai_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  enabled boolean NOT NULL DEFAULT false,
  provider text NOT NULL DEFAULT 'anthropic' CHECK (provider IN ('anthropic')),
  model text CHECK (model IN ('claude-sonnet-5-5','claude-opus-5-5','claude-haiku-5-5')),   -- NULL = Betreiber-Standard
  allowed_features text[] NOT NULL DEFAULT '{}'
    CHECK (allowed_features <@ ARRAY['compose','reply','improve','translate','summarise','subject_suggestions',
                                     'newsletter_draft','search_assist']::text[]),
  data_processing_confirmed_by uuid,
  data_processing_confirmed_at timestamptz,
  dpa_version text CHECK (length(dpa_version) <= 40),
  retention text NOT NULL DEFAULT 'none' CHECK (retention = 'none'),
  redact_pii boolean NOT NULL DEFAULT true,
  allow_mail_content boolean NOT NULL DEFAULT false,
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  -- eingeschaltet nur mit Bestätigung der Auftragsverarbeitung
  CHECK (NOT enabled OR (data_processing_confirmed_by IS NOT NULL AND data_processing_confirmed_at IS NOT NULL
                         AND dpa_version IS NOT NULL)));

-- =====================================================================================================
-- Verbrauch je Monat und Funktion (nur Zähler, keine Inhalte)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.ai_usage (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  month date NOT NULL CHECK (month = date_trunc('month', month)::date),
  feature text NOT NULL CHECK (length(feature) <= 40),
  requests int NOT NULL DEFAULT 0 CHECK (requests >= 0),
  tokens_in bigint NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
  tokens_out bigint NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, month, feature));

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ai_settings','ai_usage'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- =====================================================================================================
-- Tarif-Freigabe: ccm.org_feature(_org,'ai') aus dem Betreiber-Strang (090). Fehlt die Funktion → false.
-- Bewusst KEIN Platzhalter mit true: KI bleibt ohne Tarif-Freigabe aus.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.ai_plan_allowed(_org text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF to_regprocedure('ccm.org_feature(text,text)') IS NULL THEN
    RETURN false;
  END IF;
  EXECUTE 'SELECT ccm.org_feature($1, $2)' INTO r USING _org, 'ai';
  RETURN coalesce(r, false);
END $f$;
REVOKE ALL ON FUNCTION ccm.ai_plan_allowed(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.ai_plan_allowed(text) TO ccm_app;

-- =====================================================================================================
-- Rechte auf Tabellen (Mandantenkontext, RLS)
-- =====================================================================================================
GRANT SELECT, INSERT ON ccm.ai_settings TO ccm_app;
GRANT UPDATE (enabled, model, allowed_features, data_processing_confirmed_by, data_processing_confirmed_at, dpa_version,
              redact_pii, allow_mail_content, updated_by, updated_at) ON ccm.ai_settings TO ccm_app;
GRANT SELECT, INSERT ON ccm.ai_usage TO ccm_app;
GRANT UPDATE (requests, tokens_in, tokens_out, updated_at) ON ccm.ai_usage TO ccm_app;
RESET ROLE;
