-- RyhCC Mail – Strang Recht/Datenschutz (199): versioniertes Dokumentenregister mit Lebenszyklus, elektronische Annahme
-- (click-wrap, append-only), individuelle Verträge (AVV, Pilotvereinbarung) mit Anlagen, Unterauftragsverarbeiter (versioniert),
-- Freischalt-Gate ccm.legal_ready, Betroffenenanfragen (DSR), Einschränkung der Verarbeitung, Aufbewahrungskatalog,
-- Sicherheitsvorfälle, Freigabe für inhaltlichen Support-Zugriff, Versionen der Einwilligungstexte.
--
-- Grundsätze
--   * Nichts wird automatisch freigegeben, veröffentlicht, angenommen, unterzeichnet oder gegengezeichnet. Die Migration legt
--     keine Dokumentversion, keinen Vertrag und keine Annahme an und ändert keinen Versandmodus/Marketing-Schalter.
--   * Lebenszyklus Dokumente/Org-Bedingungen: draft → review → approved → published → in_force → superseded → archived.
--     Übergänge nur durch operator_admin mit Pflichtgrund (ccm.admin_legal_*), ausgenommen in_force/superseded, die
--     ccm.legal_worker_round zum Datum valid_from setzt – nur für bereits veröffentlichte Versionen. Ab published unveränderlich.
--   * Gate: Wechsel auf sending_mode = 'live' und Einschalten von marketing_enabled verlangen zusätzlich ccm.legal_ready
--     (Trigger auf ccm.orgs, nur bei diesem Übergang; bestehende Zustände bleiben unberührt). Ausgenommen sind nur
--     Superuser-Sitzungen (Datenbankverwaltung, Tests); die Betriebsskripte deploy/ops/set-mode.sh und marketing.sh prüfen
--     deshalb ccm.legal_assert_ready ausdrücklich.
--   * Protokoll ohne Inhalte und Adressen; Betroffenenadressen nur verschlüsselt (AES-GCM in der API) und als Hash.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- 1  Dokumentenregister
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.legal_documents (
  document_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  doc_key text NOT NULL CHECK (doc_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  version text NOT NULL CHECK (version ~ '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$'),
  language text NOT NULL CHECK (language IN ('de','en','vi')),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
  body_markdown text NOT NULL CHECK (length(body_markdown) BETWEEN 1 AND 300000),
  sha256 text NOT NULL DEFAULT '' ,
  status text NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','review','approved','published','in_force','superseded','archived')),
  valid_from date,
  replaces text CHECK (replaces IS NULL OR replaces ~ '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$'),
  review_required boolean NOT NULL DEFAULT true,
  source text NOT NULL DEFAULT 'import' CHECK (source IN ('import','manual')),
  imported_by text NOT NULL,
  approved_by text, approved_at timestamptz,
  published_by text, published_at timestamptz,
  in_force_at timestamptz, superseded_at timestamptz, superseded_by uuid, archived_at timestamptz,
  status_reason text CHECK (length(status_reason) <= 500),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (doc_key, version, language),
  CHECK (status IN ('draft','review','approved') OR (published_by IS NOT NULL AND published_at IS NOT NULL)),
  CHECK (status IN ('draft','review') OR (approved_by IS NOT NULL AND approved_at IS NOT NULL)));
CREATE INDEX IF NOT EXISTS legal_documents_key ON ccm.legal_documents(doc_key, language, status);

-- Versionen vergleichbar machen (SemVer ohne Vorabkennung)
CREATE OR REPLACE FUNCTION ccm.legal_semver(_v text) RETURNS int[] LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT string_to_array(_v, '.')::int[] $f$;

-- Erlaubte Statusübergänge (Inhalt nur im Entwurf änderbar; ab published nur noch der Status)
CREATE OR REPLACE FUNCTION ccm.legal_transition_ok(_from text, _to text) RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT (_from, _to) IN (('draft','review'), ('review','draft'), ('review','approved'), ('approved','draft'),
                          ('approved','published'), ('published','in_force'), ('in_force','superseded'),
                          ('draft','archived'), ('review','archived'), ('approved','archived'), ('published','archived'),
                          ('in_force','archived'), ('superseded','archived')) $f$;

CREATE OR REPLACE FUNCTION ccm.legal_documents_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM ccm.fail('document_immutable', jsonb_build_object('status', OLD.status)); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.sha256 := encode(public.digest(convert_to(NEW.body_markdown, 'UTF8'), 'sha256'), 'hex');
    RETURN NEW;
  END IF;
  IF (NEW.document_id, NEW.doc_key, NEW.version, NEW.language, NEW.created_at, NEW.source)
     IS DISTINCT FROM (OLD.document_id, OLD.doc_key, OLD.version, OLD.language, OLD.created_at, OLD.source) THEN
    PERFORM ccm.fail('document_immutable', '{"reason": "identity"}');
  END IF;
  IF (NEW.title, NEW.body_markdown, NEW.valid_from, NEW.replaces, NEW.review_required)
     IS DISTINCT FROM (OLD.title, OLD.body_markdown, OLD.valid_from, OLD.replaces, OLD.review_required) THEN
    IF OLD.status <> 'draft' OR NEW.status <> 'draft' THEN
      PERFORM ccm.fail('document_immutable', jsonb_build_object('status', OLD.status));
    END IF;
  END IF;
  NEW.sha256 := encode(public.digest(convert_to(NEW.body_markdown, 'UTF8'), 'sha256'), 'hex');
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT ccm.legal_transition_ok(OLD.status, NEW.status) THEN
    PERFORM ccm.fail('document_immutable', jsonb_build_object('from', OLD.status, 'to', NEW.status));
  END IF;
  IF OLD.status IN ('published','in_force','superseded','archived')
     AND (NEW.approved_by, NEW.approved_at, NEW.published_by, NEW.published_at)
         IS DISTINCT FROM (OLD.approved_by, OLD.approved_at, OLD.published_by, OLD.published_at) THEN
    PERFORM ccm.fail('document_immutable', '{"reason": "release_stamps"}');
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS legal_documents_guard ON ccm.legal_documents;
CREATE TRIGGER legal_documents_guard BEFORE INSERT OR UPDATE OR DELETE ON ccm.legal_documents
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_documents_guard();

-- Frontmatter (flaches YAML: key: value) und Text eines Markdown-Dokuments
CREATE OR REPLACE FUNCTION ccm.legal_frontmatter(_raw text) RETURNS jsonb LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE t text := replace(coalesce(_raw, ''), E'\r\n', E'\n'); rest text; p int; fm text; body text; ln text; m text[]; v text;
        meta jsonb := '{}'::jsonb;
BEGIN
  IF left(t, 4) <> E'---\n' THEN
    PERFORM ccm.fail('invalid', '{"fields": {"content": "frontmatter_missing"}}');
  END IF;
  rest := substr(t, 5);
  p := strpos(rest, E'\n---');
  IF p = 0 THEN PERFORM ccm.fail('invalid', '{"fields": {"content": "frontmatter_unterminated"}}'); END IF;
  fm := substr(rest, 1, p - 1);
  body := substr(rest, p + 4);
  body := substr(body, coalesce(nullif(strpos(body, E'\n'), 0), length(body)) + 1);
  FOREACH ln IN ARRAY string_to_array(fm, E'\n') LOOP
    m := regexp_match(ln, '^\s*([a-z_]+)\s*:\s*(.*?)\s*$');
    CONTINUE WHEN m IS NULL;
    v := m[2];
    IF length(v) >= 2 AND ((left(v, 1) = '"' AND right(v, 1) = '"') OR (left(v, 1) = '''' AND right(v, 1) = '''')) THEN
      v := substr(v, 2, length(v) - 2);
    END IF;
    meta := meta || jsonb_build_object(m[1], CASE WHEN v IN ('', 'null', '~') THEN NULL ELSE v END);
  END LOOP;
  RETURN jsonb_build_object('meta', meta, 'body', btrim(body, E'\n'));
END $f$;

-- Import (Betreiber-Endpunkt und tools/legal-import): legt immer draft an; idempotent über sha256.
-- Gleiche Version mit anderem Text: im Entwurf ersetzt, sonst 'conflict' (neue Version nötig).
CREATE OR REPLACE FUNCTION ccm.legal_doc_import(_raw text, _by text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE x jsonb := ccm.legal_frontmatter(_raw); m jsonb := x->'meta'; body text := x->>'body'; d ccm.legal_documents;
        sha text; vf date; rr boolean := true; errs jsonb := '{}'::jsonb;
BEGIN
  IF coalesce(m->>'doc_key', '') !~ '^[a-z][a-z0-9_]{1,39}$' THEN errs := errs || '{"doc_key": "invalid"}'; END IF;
  IF coalesce(m->>'version', '') !~ '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$' THEN errs := errs || '{"version": "invalid"}'; END IF;
  IF coalesce(m->>'language', '') NOT IN ('de','en','vi') THEN errs := errs || '{"language": "invalid"}'; END IF;
  IF length(btrim(coalesce(m->>'title', ''))) NOT BETWEEN 1 AND 200 THEN errs := errs || '{"title": "invalid"}'; END IF;
  IF length(coalesce(body, '')) NOT BETWEEN 1 AND 300000 THEN errs := errs || '{"body": "invalid"}'; END IF;
  IF m->>'replaces' IS NOT NULL AND m->>'replaces' !~ '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$' THEN errs := errs || '{"replaces": "invalid"}'; END IF;
  IF m->>'valid_from' IS NOT NULL THEN
    IF m->>'valid_from' !~ '^\d{4}-\d{2}-\d{2}$' THEN errs := errs || '{"valid_from": "invalid"}'; ELSE vf := (m->>'valid_from')::date; END IF;
  END IF;
  IF m->>'review_required' IS NOT NULL THEN rr := lower(m->>'review_required') NOT IN ('false','no','0'); END IF;
  IF errs <> '{}'::jsonb THEN PERFORM ccm.fail('invalid', jsonb_build_object('fields', errs, 'doc_key', m->>'doc_key')); END IF;
  sha := encode(public.digest(convert_to(body, 'UTF8'), 'sha256'), 'hex');
  SELECT * INTO d FROM ccm.legal_documents
   WHERE doc_key = m->>'doc_key' AND version = m->>'version' AND language = m->>'language' FOR UPDATE;
  IF FOUND THEN
    IF d.sha256 = sha AND d.title = btrim(m->>'title') THEN
      RETURN jsonb_build_object('document_id', d.document_id, 'doc_key', d.doc_key, 'version', d.version, 'language', d.language,
                                'status', d.status, 'sha256', d.sha256, 'result', 'unchanged');
    END IF;
    IF d.status <> 'draft' THEN
      PERFORM ccm.fail('conflict', jsonb_build_object('reason', 'version_locked', 'doc_key', d.doc_key, 'version', d.version,
                                                      'language', d.language, 'status', d.status));
    END IF;
    UPDATE ccm.legal_documents SET title = btrim(m->>'title'), body_markdown = body, valid_from = vf, replaces = m->>'replaces',
           review_required = rr, imported_by = _by WHERE document_id = d.document_id RETURNING * INTO d;
    RETURN jsonb_build_object('document_id', d.document_id, 'doc_key', d.doc_key, 'version', d.version, 'language', d.language,
                              'status', d.status, 'sha256', d.sha256, 'result', 'updated');
  END IF;
  INSERT INTO ccm.legal_documents(doc_key, version, language, title, body_markdown, valid_from, replaces, review_required, imported_by)
  VALUES (m->>'doc_key', m->>'version', m->>'language', btrim(m->>'title'), body, vf, m->>'replaces', rr, _by)
  RETURNING * INTO d;
  RETURN jsonb_build_object('document_id', d.document_id, 'doc_key', d.doc_key, 'version', d.version, 'language', d.language,
                            'status', d.status, 'sha256', d.sha256, 'result', 'created');
END $f$;

-- Pflichtdokumente (Daten, nicht Code). requirement: accept (click-wrap), contract (gegengezeichneter Vertrag),
-- acknowledge_list (veröffentlichte Unterauftragsverarbeiterliste zur Kenntnis). plans NULL = alle Tarife.
CREATE TABLE IF NOT EXISTS ccm.legal_requirements (
  doc_key text PRIMARY KEY CHECK (doc_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  requirement text NOT NULL CHECK (requirement IN ('accept','contract','acknowledge_list')),
  plans text[],
  active boolean NOT NULL DEFAULT true,
  note text CHECK (length(note) <= 300));
INSERT INTO ccm.legal_requirements(doc_key, requirement, plans, note) VALUES
  ('agb', 'accept', NULL, 'AGB per click-wrap (Oberfläche: terms)'),
  ('datenschutz', 'accept', NULL, 'Datenschutzhinweise per click-wrap (Oberfläche: privacy)'),
  ('avv', 'contract', NULL, 'AVV mit Anlagen TOM und Unterauftragsverarbeitern, gegengezeichnet'),
  ('subprocessor_list', 'acknowledge_list', NULL, 'Unterauftragsverarbeiterliste zur Kenntnis'),
  ('pilot_agreement', 'contract', ARRAY['pilot'], 'Pilotvereinbarung nur im Pilot-Tarif')
ON CONFLICT (doc_key) DO NOTHING;

-- =====================================================================================================
-- 2  Unterauftragsverarbeiter (versioniert, Historie) und veröffentlichte Listen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.legal_subprocessors (
  subprocessor_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 200),
  purpose text NOT NULL CHECK (length(btrim(purpose)) BETWEEN 1 AND 1000),
  data_categories text[] NOT NULL DEFAULT '{}' CHECK (cardinality(data_categories) <= 30),
  locations text[] NOT NULL DEFAULT '{}' CHECK (cardinality(locations) <= 20),
  legal_basis text CHECK (length(legal_basis) <= 500),
  transfer_mechanism text CHECK (length(transfer_mechanism) <= 500),
  status text NOT NULL DEFAULT 'planned' CHECK (status IN ('active','planned','disabled')),
  valid_from date,
  version int NOT NULL DEFAULT 1,
  updated_by text, updated_at timestamptz NOT NULL DEFAULT now(), created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS ccm.legal_subprocessor_history (
  subprocessor_id uuid NOT NULL REFERENCES ccm.legal_subprocessors(subprocessor_id),
  version int NOT NULL,
  snapshot jsonb NOT NULL,
  changed_by text, reason text CHECK (length(reason) <= 500),
  changed_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (subprocessor_id, version));

-- Historie entsteht AFTER, damit der FK auf eine bestehende Zeile zeigt
CREATE OR REPLACE FUNCTION ccm.legal_subprocessors_stamp() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'DELETE' THEN PERFORM ccm.fail('append_only'); END IF;
  IF TG_OP = 'UPDATE' THEN NEW.version := OLD.version + 1; NEW.created_at := OLD.created_at; ELSE NEW.version := 1; END IF;
  NEW.updated_at := now();
  NEW.updated_by := coalesce(nullif(current_setting('ccm.actor', true), ''), 'sql:' || session_user);
  RETURN NEW;
END $f$;
CREATE OR REPLACE FUNCTION ccm.legal_subprocessors_hist() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  INSERT INTO ccm.legal_subprocessor_history(subprocessor_id, version, snapshot, changed_by, reason)
  VALUES (NEW.subprocessor_id, NEW.version, to_jsonb(NEW), NEW.updated_by, left(nullif(current_setting('ccm.reason', true), ''), 500))
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS legal_subprocessors_stamp ON ccm.legal_subprocessors;
CREATE TRIGGER legal_subprocessors_stamp BEFORE INSERT OR UPDATE OR DELETE ON ccm.legal_subprocessors
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_subprocessors_stamp();
DROP TRIGGER IF EXISTS legal_subprocessors_hist ON ccm.legal_subprocessors;
CREATE TRIGGER legal_subprocessors_hist AFTER INSERT OR UPDATE ON ccm.legal_subprocessors
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_subprocessors_hist();

-- Veröffentlichte Liste = unveränderlicher Schnappschuss der Einträge (aktiv + vorgesehen). Grundlage für Anlage 2 des AVV,
-- für die Kenntnisnahme und später für Änderungsmitteilungen an Kunden (kein Versand in diesem Strang).
CREATE TABLE IF NOT EXISTS ccm.legal_subprocessor_lists (
  list_version int PRIMARY KEY CHECK (list_version >= 1),
  snapshot jsonb NOT NULL CHECK (jsonb_typeof(snapshot) = 'array'),
  sha256 text NOT NULL,
  valid_from date,
  published_by text NOT NULL, published_at timestamptz NOT NULL DEFAULT now(),
  reason text CHECK (length(reason) <= 500));

CREATE OR REPLACE FUNCTION ccm.legal_append_only() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  PERFORM ccm.fail('append_only', jsonb_build_object('table', TG_TABLE_NAME));
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS legal_subprocessor_lists_ro ON ccm.legal_subprocessor_lists;
CREATE TRIGGER legal_subprocessor_lists_ro BEFORE UPDATE OR DELETE ON ccm.legal_subprocessor_lists
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_append_only();
DROP TRIGGER IF EXISTS legal_subprocessor_history_ro ON ccm.legal_subprocessor_history;
CREATE TRIGGER legal_subprocessor_history_ro BEFORE UPDATE OR DELETE ON ccm.legal_subprocessor_history
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_append_only();

-- =====================================================================================================
-- 3  Annahmen (append-only)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.legal_acceptances (
  acceptance_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  doc_key text NOT NULL CHECK (doc_key ~ '^[a-z][a-z0-9_]{1,39}$'),
  version text NOT NULL CHECK (length(version) BETWEEN 1 AND 20),
  language text CHECK (language IN ('de','en','vi')),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  method text NOT NULL CHECK (method IN ('click_wrap','acknowledgement')),
  signer_role text NOT NULL CHECK (length(signer_role) BETWEEN 1 AND 40),
  authority_confirmed boolean NOT NULL CHECK (authority_confirmed),
  signatory_title text CHECK (length(signatory_title) <= 120),     -- Rolle/Funktion der unterzeichnenden Person
  signatory_name text CHECK (length(signatory_name) <= 120),
  signatory_email text CHECK (length(signatory_email) <= 254),
  ip_prefix inet,
  ua_hash bytea CHECK (octet_length(ua_hash) = 32),
  accepted_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS legal_acceptances_once ON ccm.legal_acceptances(org_id, doc_key, version, coalesce(language, '-'));
DROP TRIGGER IF EXISTS legal_acceptances_ro ON ccm.legal_acceptances;
CREATE TRIGGER legal_acceptances_ro BEFORE UPDATE OR DELETE ON ccm.legal_acceptances
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_append_only();

-- =====================================================================================================
-- 4  Individuelle Bedingungen je Organisation (Pilotbedingungen, Sonderbedingungen, Anlagen)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.legal_org_terms (
  term_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('pilot_terms','special_terms','annex')),
  applies_to text NOT NULL DEFAULT 'any' CHECK (applies_to IN ('avv','pilot_agreement','any')),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
  version text NOT NULL CHECK (version ~ '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$'),
  body_markdown text CHECK (length(body_markdown) <= 200000),
  pdf bytea CHECK (octet_length(pdf) <= 5242880),
  sha256 text NOT NULL DEFAULT '',
  status text NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','review','approved','published','in_force','superseded','archived')),
  created_by text NOT NULL,
  approved_by text, approved_at timestamptz, published_by text, published_at timestamptz,
  status_reason text CHECK (length(status_reason) <= 500),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, kind, title, version),
  CHECK (body_markdown IS NOT NULL OR pdf IS NOT NULL));

CREATE OR REPLACE FUNCTION ccm.legal_org_terms_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'draft' THEN PERFORM ccm.fail('document_immutable', jsonb_build_object('status', OLD.status)); END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF (NEW.term_id, NEW.org_id, NEW.kind, NEW.version, NEW.created_at) IS DISTINCT FROM (OLD.term_id, OLD.org_id, OLD.kind, OLD.version, OLD.created_at)
       OR ((NEW.title, NEW.body_markdown, NEW.pdf, NEW.applies_to) IS DISTINCT FROM (OLD.title, OLD.body_markdown, OLD.pdf, OLD.applies_to)
           AND (OLD.status <> 'draft' OR NEW.status <> 'draft')) THEN
      PERFORM ccm.fail('document_immutable', jsonb_build_object('status', OLD.status));
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT ccm.legal_transition_ok(OLD.status, NEW.status) THEN
      PERFORM ccm.fail('document_immutable', jsonb_build_object('from', OLD.status, 'to', NEW.status));
    END IF;
  END IF;
  NEW.sha256 := encode(public.digest(coalesce(convert_to(NEW.body_markdown, 'UTF8'), '\x'::bytea) || coalesce(NEW.pdf, '\x'::bytea), 'sha256'), 'hex');
  NEW.updated_at := now();
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS legal_org_terms_guard ON ccm.legal_org_terms;
CREATE TRIGGER legal_org_terms_guard BEFORE INSERT OR UPDATE OR DELETE ON ccm.legal_org_terms
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_org_terms_guard();

-- =====================================================================================================
-- 5  Verträge (AVV, Pilotvereinbarung): Text und Hash unveränderlich; Gegenzeichnung nur über die Betreiberfunktion
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.legal_contracts (
  contract_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('avv','pilot_agreement')),
  language text NOT NULL CHECK (language IN ('de','en','vi')),
  documents jsonb NOT NULL CHECK (jsonb_typeof(documents) = 'object'),   -- verwendete Versionen (Dokumente, Liste, Org-Bedingungen)
  rendered_text text NOT NULL CHECK (length(rendered_text) BETWEEN 1 AND 1000000),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  preview boolean NOT NULL DEFAULT false,         -- aus nicht veröffentlichten Versionen (nur Betreiber): nie unterzeichenbar
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','signed_customer','countersigned','terminated','superseded')),
  signatory_name text NOT NULL CHECK (length(btrim(signatory_name)) BETWEEN 2 AND 120),
  signatory_title text CHECK (length(signatory_title) <= 120),
  signatory_email text CHECK (length(signatory_email) <= 254),
  created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  customer_signed_by uuid, customer_signed_at timestamptz, customer_ip inet, customer_ua_hash bytea,
  countersigned_by text, countersigned_at timestamptz,
  terminated_by text, terminated_at timestamptz, termination_reason text CHECK (length(termination_reason) <= 500),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (status = 'draft' OR status = 'superseded' OR (customer_signed_by IS NOT NULL AND customer_signed_at IS NOT NULL)),
  CHECK (status NOT IN ('countersigned') OR (countersigned_by IS NOT NULL AND countersigned_at IS NOT NULL)),
  CHECK (NOT preview OR status IN ('draft','superseded')));
CREATE INDEX IF NOT EXISTS legal_contracts_org ON ccm.legal_contracts(org_id, created_at DESC);

CREATE OR REPLACE FUNCTION ccm.legal_contracts_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
DECLARE su boolean := EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = session_user AND rolsuper);
        owner boolean := current_user = 'ccm_owner';
BEGIN
  IF TG_OP = 'DELETE' THEN PERFORM ccm.fail('document_immutable'); END IF;
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'draft' AND NOT su THEN PERFORM ccm.fail('document_immutable', '{"reason": "insert_not_draft"}'); END IF;
    IF NEW.sha256 <> encode(public.digest(convert_to(NEW.rendered_text, 'UTF8'), 'sha256'), 'hex') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"sha256": "mismatch"}}');
    END IF;
    RETURN NEW;
  END IF;
  IF (NEW.contract_id, NEW.org_id, NEW.kind, NEW.language, NEW.documents, NEW.rendered_text, NEW.sha256, NEW.preview,
      NEW.signatory_name, NEW.created_by, NEW.created_at)
     IS DISTINCT FROM (OLD.contract_id, OLD.org_id, OLD.kind, OLD.language, OLD.documents, OLD.rendered_text, OLD.sha256, OLD.preview,
                       OLD.signatory_name, OLD.created_by, OLD.created_at) THEN
    PERFORM ccm.fail('document_immutable', '{"reason": "content"}');
  END IF;
  IF OLD.status <> 'draft' AND (NEW.signatory_title, NEW.signatory_email, NEW.customer_signed_by, NEW.customer_signed_at, NEW.customer_ip, NEW.customer_ua_hash)
     IS DISTINCT FROM (OLD.signatory_title, OLD.signatory_email, OLD.customer_signed_by, OLD.customer_signed_at, OLD.customer_ip, OLD.customer_ua_hash) THEN
    PERFORM ccm.fail('document_immutable', '{"reason": "signed"}');
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status THEN
    IF NOT ((OLD.status, NEW.status) IN (('draft','signed_customer'), ('draft','superseded'))
            OR (owner AND (OLD.status, NEW.status) IN (('signed_customer','countersigned'), ('signed_customer','terminated'),
                                                        ('countersigned','terminated'), ('draft','terminated')))) THEN
      PERFORM ccm.fail('document_immutable', jsonb_build_object('from', OLD.status, 'to', NEW.status));
    END IF;
  END IF;
  IF NOT owner AND (NEW.countersigned_by, NEW.countersigned_at, NEW.terminated_by, NEW.terminated_at, NEW.termination_reason)
     IS DISTINCT FROM (OLD.countersigned_by, OLD.countersigned_at, OLD.terminated_by, OLD.terminated_at, OLD.termination_reason) THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS legal_contracts_guard ON ccm.legal_contracts;
CREATE TRIGGER legal_contracts_guard BEFORE INSERT OR UPDATE OR DELETE ON ccm.legal_contracts
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_contracts_guard();

-- Vertragsangaben je Organisation, die nicht aus Stammdaten stammen (docs/legal/PLATZHALTER.md: Rechtsform, Register,
-- Vertretung, Vergütung, Pilotzeitraum, Gerichtsstand …). Pflege durch den Betreiber; die Organisation ergänzt eigene Angaben
-- beim Erzeugen (nur Kundenfelder). Werte sind Vertragsinhalt, keine Geheimnisse.
CREATE TABLE IF NOT EXISTS ccm.legal_contract_fields (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  fields jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(fields) = 'object' AND octet_length(fields::text) <= 50000),
  updated_by text, updated_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- 6  Freischalt-Gate
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.legal_status_raw(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE pl text; r record; ok boolean; avail boolean; reason text; items jsonb := '[]'::jsonb; lv int;
BEGIN
  SELECT plan_id INTO pl FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  FOR r IN SELECT * FROM ccm.legal_requirements WHERE active AND (plans IS NULL OR pl = ANY (plans)) ORDER BY doc_key LOOP
    IF r.requirement = 'accept' THEN
      avail := EXISTS (SELECT 1 FROM ccm.legal_documents WHERE doc_key = r.doc_key AND status IN ('published','in_force'));
      ok := EXISTS (SELECT 1 FROM ccm.legal_acceptances a JOIN ccm.legal_documents d
                      ON d.doc_key = a.doc_key AND d.version = a.version AND d.language = a.language AND d.sha256 = a.sha256
                     WHERE a.org_id = _org AND a.doc_key = r.doc_key AND d.status IN ('published','in_force'));
      reason := CASE WHEN ok THEN NULL WHEN NOT avail THEN 'not_published' ELSE 'not_accepted' END;
    ELSIF r.requirement = 'contract' THEN
      avail := EXISTS (SELECT 1 FROM ccm.legal_documents WHERE doc_key = r.doc_key AND status IN ('published','in_force'));
      ok := EXISTS (SELECT 1 FROM ccm.legal_contracts WHERE org_id = _org AND kind = r.doc_key AND status = 'countersigned');
      reason := CASE WHEN ok THEN NULL
                     WHEN EXISTS (SELECT 1 FROM ccm.legal_contracts WHERE org_id = _org AND kind = r.doc_key AND status = 'signed_customer')
                       THEN 'awaiting_countersignature'
                     WHEN NOT avail THEN 'not_published' ELSE 'not_signed' END;
    ELSE
      SELECT max(list_version) INTO lv FROM ccm.legal_subprocessor_lists;
      ok := lv IS NOT NULL AND EXISTS (SELECT 1 FROM ccm.legal_acceptances WHERE org_id = _org AND doc_key = r.doc_key
                                                                              AND version = lv::text);
      reason := CASE WHEN ok THEN NULL WHEN lv IS NULL THEN 'not_published' ELSE 'not_acknowledged' END;
    END IF;
    items := items || jsonb_build_object('doc_key', r.doc_key, 'requirement', r.requirement, 'ok', ok, 'reason', reason);
  END LOOP;
  RETURN jsonb_build_object('org_id', _org, 'ready', NOT EXISTS (SELECT 1 FROM jsonb_array_elements(items) x WHERE NOT (x->>'ok')::boolean),
                            'items', items,
                            'missing', (SELECT coalesce(jsonb_agg(x), '[]'::jsonb) FROM jsonb_array_elements(items) x WHERE NOT (x->>'ok')::boolean));
END $f$;

CREATE OR REPLACE FUNCTION ccm.legal_status(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN ccm.legal_status_raw(_org);
END $f$;

CREATE OR REPLACE FUNCTION ccm.legal_ready(_org text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT (ccm.legal_status(_org)->>'ready')::boolean $f$;

-- Für Betriebsskripte (Superuser): bricht ab, wenn die Organisation rechtlich nicht freigabebereit ist
CREATE OR REPLACE FUNCTION ccm.legal_assert_ready(_org text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE st jsonb := ccm.legal_status_raw(_org);
BEGIN
  IF NOT (st->>'ready')::boolean THEN PERFORM ccm.fail('legal_not_ready', jsonb_build_object('missing', st->'missing')); END IF;
  RETURN true;
END $f$;

-- Gate: nur beim Übergang auf live bzw. Marketing an; zusätzlich zu allen bestehenden Bedingungen (die im aufrufenden
-- Code bleiben). Superuser-Sitzungen ausgenommen (siehe Kopf).
CREATE OR REPLACE FUNCTION ccm.orgs_legal_gate() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ((NEW.sending_mode = 'live' AND OLD.sending_mode IS DISTINCT FROM 'live')
          OR (NEW.marketing_enabled AND NOT OLD.marketing_enabled)) THEN
    RETURN NEW;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = session_user AND rolsuper) THEN RETURN NEW; END IF;
  PERFORM ccm.legal_assert_ready(NEW.org_id);
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS orgs_legal_gate ON ccm.orgs;
CREATE TRIGGER orgs_legal_gate BEFORE UPDATE OF sending_mode, marketing_enabled ON ccm.orgs
  FOR EACH ROW EXECUTE FUNCTION ccm.orgs_legal_gate();

-- Quellen für die Vertragserzeugung (Text rendert die API). _unpublished nur für Betreiber (Vorschau, nie unterzeichenbar).
CREATE OR REPLACE FUNCTION ccm.legal_contract_sources_raw(_org text, _kind text, _lang text, _unpublished boolean) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; st text[] := CASE WHEN _unpublished THEN ARRAY['draft','review','approved','published','in_force']
                                        ELSE ARRAY['published','in_force'] END;
        docs jsonb := '{}'::jsonb; k text; d ccm.legal_documents; lst ccm.legal_subprocessor_lists; missing jsonb := '[]'::jsonb;
        keys text[] := CASE WHEN _kind = 'avv' THEN ARRAY['avv','tom'] ELSE ARRAY[_kind] END;
BEGIN
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _kind NOT IN ('avv','pilot_agreement') THEN PERFORM ccm.fail('invalid', '{"fields": {"kind": "invalid"}}'); END IF;
  IF _lang NOT IN ('de','en','vi') THEN PERFORM ccm.fail('invalid', '{"fields": {"language": "invalid"}}'); END IF;
  FOREACH k IN ARRAY keys LOOP
    SELECT * INTO d FROM ccm.legal_documents WHERE doc_key = k AND language = _lang AND status = ANY (st)
     ORDER BY (status IN ('published','in_force')) DESC, ccm.legal_semver(version) DESC LIMIT 1;
    IF NOT FOUND THEN
      missing := missing || jsonb_build_object('doc_key', k, 'language', _lang);
    ELSE
      docs := docs || jsonb_build_object(k, jsonb_build_object('document_id', d.document_id, 'version', d.version, 'language', d.language,
                                                               'title', d.title, 'sha256', d.sha256, 'status', d.status,
                                                               'body', d.body_markdown));
    END IF;
  END LOOP;
  IF _kind = 'avv' THEN
    SELECT * INTO lst FROM ccm.legal_subprocessor_lists ORDER BY list_version DESC LIMIT 1;
    IF NOT FOUND THEN missing := missing || '{"doc_key": "subprocessor_list"}'::jsonb; END IF;
  END IF;
  IF missing <> '[]'::jsonb THEN PERFORM ccm.fail('document_not_released', jsonb_build_object('missing', missing)); END IF;
  RETURN jsonb_build_object(
    'org', jsonb_build_object('org_id', o.org_id, 'legal_name', o.legal_name, 'legal_address', o.legal_address,
                              'legal_email', o.legal_email, 'display_name', o.display_name, 'country', o.country,
                              'legal_register', o.legal_register),
    'plan_name', (SELECT p.name FROM ccm.plans p WHERE p.plan_id = o.plan_id),
    'system', jsonb_build_object(
      'plan', (SELECT jsonb_build_object('monthly_cap', p.monthly_cap, 'max_members', p.max_members, 'max_contacts', p.max_contacts,
                                         'storage_bytes', p.storage_bytes, 'daily_cap', p.daily_cap) FROM ccm.plans p WHERE p.plan_id = o.plan_id),
      'retention', (SELECT jsonb_build_object('trash_days', r.trash_days, 'mail_years', r.mail_years, 'campaign_years', r.campaign_years)
                      FROM ccm.org_retention r WHERE r.org_id = o.org_id),
      'tracking_mode', (SELECT t.mode FROM ccm.tracking_settings t WHERE t.org_id = o.org_id),
      'ai_enabled', coalesce((SELECT a.enabled FROM ccm.ai_settings a WHERE a.org_id = o.org_id), false),
      'sending_domain', (SELECT s.domain FROM ccm.sender_identities s WHERE s.org_id = o.org_id AND s.is_default LIMIT 1),
      'reply_to', (SELECT s.reply_to FROM ccm.sender_identities s WHERE s.org_id = o.org_id AND s.is_default LIMIT 1),
      'test_recipients', (SELECT coalesce(jsonb_agg(x.email_norm ORDER BY x.email_norm), '[]'::jsonb) FROM ccm.test_recipients x
                           WHERE x.org_id = o.org_id),
      'features', coalesce(ccm.feature_flags(o.org_id), '{}'::jsonb)),
    'fields', coalesce((SELECT f.fields FROM ccm.legal_contract_fields f WHERE f.org_id = o.org_id), '{}'::jsonb),
    'documents', docs,
    'subprocessor_list', CASE WHEN lst.list_version IS NULL THEN NULL
                              ELSE jsonb_build_object('list_version', lst.list_version, 'sha256', lst.sha256, 'entries', lst.snapshot) END,
    'terms', (SELECT coalesce(jsonb_agg(jsonb_build_object('term_id', t.term_id, 'kind', t.kind, 'title', t.title, 'version', t.version,
                                                           'sha256', t.sha256, 'status', t.status, 'body', t.body_markdown,
                                                           'has_pdf', t.pdf IS NOT NULL) ORDER BY t.created_at), '[]'::jsonb)
                FROM ccm.legal_org_terms t
               WHERE t.org_id = _org AND t.applies_to IN (_kind, 'any') AND t.status = ANY (st)));
END $f$;

CREATE OR REPLACE FUNCTION ccm.legal_contract_sources(_org text, _kind text, _lang text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN ccm.legal_contract_sources_raw(_org, _kind, _lang, false);
END $f$;

-- Vor der Kundenunterschrift: alle verwendeten Versionen müssen noch veröffentlicht/in Kraft sein
CREATE OR REPLACE FUNCTION ccm.legal_contract_current(_contract uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE c ccm.legal_contracts; e record; bad jsonb := '[]'::jsonb;
BEGIN
  SELECT * INTO c FROM ccm.legal_contracts WHERE contract_id = _contract;
  IF NOT FOUND OR NOT ccm.org_guard(c.org_id) THEN PERFORM ccm.fail('not_found'); END IF;
  FOR e IN SELECT key, value FROM jsonb_each(c.documents->'documents') LOOP
    IF NOT EXISTS (SELECT 1 FROM ccm.legal_documents WHERE document_id = (e.value->>'document_id')::uuid
                                                       AND sha256 = e.value->>'sha256' AND status IN ('published','in_force')) THEN
      bad := bad || jsonb_build_object('doc_key', e.key, 'version', e.value->>'version');
    END IF;
  END LOOP;
  FOR e IN SELECT value FROM jsonb_array_elements(coalesce(c.documents->'terms', '[]'::jsonb)) LOOP
    IF NOT EXISTS (SELECT 1 FROM ccm.legal_org_terms WHERE term_id = (e.value->>'term_id')::uuid AND sha256 = e.value->>'sha256'
                                                       AND status IN ('published','in_force')) THEN
      bad := bad || jsonb_build_object('term_id', e.value->>'term_id');
    END IF;
  END LOOP;
  RETURN jsonb_build_object('current', bad = '[]'::jsonb AND NOT c.preview, 'outdated', bad, 'preview', c.preview);
END $f$;

-- =====================================================================================================
-- 7  Betroffenenrechte
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.dsr_deadlines (
  jurisdiction text PRIMARY KEY CHECK (jurisdiction ~ '^[a-z]{2,10}$'),
  days int NOT NULL CHECK (days BETWEEN 1 AND 90),
  note text CHECK (length(note) <= 300),
  updated_by text, updated_at timestamptz NOT NULL DEFAULT now());
INSERT INTO ccm.dsr_deadlines(jurisdiction, days, note, updated_by) VALUES
  ('eu', 30, 'DSGVO Art. 12 Abs. 3: ein Monat (Verlängerung um zwei Monate möglich)', 'migration-199'),
  ('vn', 30, 'Vietnam (Dekret 13/2023 / PDPL): Frist rechtlich prüfen, ggf. kürzer', 'migration-199'),
  ('other', 30, 'Standard', 'migration-199')
ON CONFLICT (jurisdiction) DO NOTHING;

CREATE TABLE IF NOT EXISTS ccm.dsr_requests (
  dsr_id uuid PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('access','rectification','erasure','restriction','objection','portability')),
  subject_hash bytea NOT NULL CHECK (octet_length(subject_hash) = 32),   -- ccm.email_hash(org, email_norm)
  subject_enc bytea,                                                     -- AES-256-GCM (API), AAD 'dsr:<id>'; nach Frist gelöscht
  contact_id uuid,
  jurisdiction text NOT NULL REFERENCES ccm.dsr_deadlines(jurisdiction),
  received_at timestamptz NOT NULL,
  due_at timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','completed','rejected')),
  handled_by uuid,
  evidence jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(evidence) = 'array'),
  note text CHECK (length(note) <= 1000),
  created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
  warned_at timestamptz, overdue_flagged_at timestamptz,
  CHECK (due_at >= received_at));
CREATE INDEX IF NOT EXISTS dsr_requests_org ON ccm.dsr_requests(org_id, created_at DESC, dsr_id DESC);
CREATE INDEX IF NOT EXISTS dsr_requests_due ON ccm.dsr_requests(due_at) WHERE status IN ('open','in_progress');

-- Einschränkung der Verarbeitung (Art. 18): kein Versand (Sperre 'manual'/'all'), keine Automation, keine KI-Verarbeitung
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS processing_restricted boolean NOT NULL DEFAULT false;
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS restricted_at timestamptz;

CREATE OR REPLACE FUNCTION ccm.privacy_restrict(_org text, _contact uuid, _on boolean, _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k ccm.contacts; h bytea; n_runs int := 0; sup boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  h := ccm.email_hash(_org, k.email_norm);
  IF _on THEN
    UPDATE ccm.contacts SET processing_restricted = true, restricted_at = now() WHERE contact_id = _contact;
    INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
    VALUES (_org, h, 'manual', 'all', 'dsr_restriction') ON CONFLICT DO NOTHING;
    UPDATE ccm.automation_runs SET status = 'cancelled', last_reason = 'processing_restricted', finished_at = now(), updated_at = now()
     WHERE org_id = _org AND contact_id = _contact AND status IN ('active','blocked');
    GET DIAGNOSTICS n_runs = ROW_COUNT;
  ELSE
    UPDATE ccm.contacts SET processing_restricted = false, restricted_at = NULL WHERE contact_id = _contact;
    DELETE FROM ccm.suppressions WHERE org_id = _org AND email_hash = h AND scope = 'all' AND reason = 'manual'
                                   AND source_event = 'dsr_restriction';
  END IF;
  sup := EXISTS (SELECT 1 FROM ccm.suppressions WHERE org_id = _org AND email_hash = h AND scope = 'all');
  PERFORM ccm.log(_org, _user, NULL, CASE WHEN _on THEN 'privacy.restricted' ELSE 'privacy.restriction_lifted' END,
                  'contact', _contact::text, jsonb_build_object('automation_runs_cancelled', n_runs), _ip);
  RETURN jsonb_build_object('restricted', _on, 'automation_runs_cancelled', n_runs, 'sending_blocked', sup);
END $f$;

-- Widerspruch (Art. 21): Marketing-Sperre und Messungs-Widerspruch (nur Hashes); Widerruf der Einwilligung macht die API
-- über den bestehenden Endpunkt /api/contacts/{id}/consents/withdraw.
CREATE OR REPLACE FUNCTION ccm.privacy_object(_org text, _contact uuid, _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k ccm.contacts; h bytea;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  h := ccm.email_hash(_org, k.email_norm);
  INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
  VALUES (_org, h, 'manual', 'marketing', 'dsr_objection') ON CONFLICT DO NOTHING;
  INSERT INTO ccm.tracking_optouts(org_id, email_hash) VALUES (_org, h) ON CONFLICT DO NOTHING;
  PERFORM ccm.log(_org, _user, NULL, 'privacy.objection', 'contact', _contact::text, '{}'::jsonb, _ip);
  RETURN jsonb_build_object('marketing_suppressed', true, 'tracking_opted_out', true);
END $f$;

-- Löschung: Gästelisten-Einträge nur mit Adresse (ohne Kontaktbezug) – fehlten bisher im „Kontakt vergessen“ (Lücke);
-- danach ruft die API den bestehenden Endpunkt /api/contacts/{id}/forget.
CREATE OR REPLACE FUNCTION ccm.privacy_erase_extras(_org text, _hash bytea, _email_norm text, _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n_inv int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF ccm.email_hash(_org, _email_norm) <> _hash THEN PERFORM ccm.fail('invalid', '{"fields": {"confirm_email": "mismatch"}}'); END IF;
  DELETE FROM ccm.event_invitees WHERE org_id = _org AND email_norm = _email_norm AND contact_id IS NULL;
  GET DIAGNOSTICS n_inv = ROW_COUNT;
  INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
  VALUES (_org, _hash, 'manual', 'all', 'forget') ON CONFLICT DO NOTHING;
  PERFORM ccm.log(_org, _user, NULL, 'privacy.erased_extras', 'dsr', NULL, jsonb_build_object('event_invitees', n_inv), _ip);
  RETURN jsonb_build_object('event_invitees', n_inv, 'suppressed', true);
END $f$;

-- Auskunft: Bereiche, die /api/contacts/{id}/data-export bisher nicht enthielt (Lücke). Teilweise ohne App-Leserecht
-- (Umfrageantworten, Öffnungs-/Klickereignisse, Messungs-Widerspruch), daher hier gebündelt und mandantengeprüft.
CREATE OR REPLACE FUNCTION ccm.privacy_export_extras(_org text, _contact uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k ccm.contacts; h bytea; jobs uuid[];
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  h := ccm.email_hash(_org, k.email_norm);
  jobs := ARRAY(SELECT r.job_id FROM ccm.message_recipients r
                 WHERE r.org_id = _org AND (r.contact_id = _contact OR r.email_norm = k.email_norm));
  RETURN jsonb_build_object(
    'contact_extra', jsonb_build_object('custom', k.custom, 'position', k.position, 'department', k.department, 'phone', k.phone,
                                        'birthday', k.birthday, 'timezone', k.timezone,
                                        'processing_restricted', k.processing_restricted, 'restricted_at', k.restricted_at),
    'form_signups', (SELECT coalesce(jsonb_agg(jsonb_build_object('signup_id', s.signup_id, 'form_id', s.form_id, 'status', s.status,
                                                                  'created_at', s.created_at, 'confirmed_at', s.confirmed_at)
                                               ORDER BY s.created_at), '[]'::jsonb)
                       FROM ccm.form_signups s WHERE s.org_id = _org AND s.contact_id = _contact),
    'automation_runs', (SELECT coalesce(jsonb_agg(jsonb_build_object('run_id', a.run_id, 'automation_id', a.automation_id,
                                                                     'automation', au.name, 'status', a.status,
                                                                     'enrolled_at', a.enrolled_at, 'finished_at', a.finished_at,
                                                                     'history', a.history) ORDER BY a.enrolled_at), '[]'::jsonb)
                          FROM ccm.automation_runs a LEFT JOIN ccm.automations au ON au.automation_id = a.automation_id
                         WHERE a.org_id = _org AND a.contact_id = _contact),
    'event_invitations', (SELECT coalesce(jsonb_agg(jsonb_build_object('event_id', i.event_id, 'event', e.title, 'starts_at', e.starts_at,
                                                                       'status', i.status, 'plus_ones', i.plus_ones, 'comment', i.comment,
                                                                       'name', i.name, 'responded_at', i.responded_at,
                                                                       'invited_at', i.invited_at) ORDER BY i.created_at), '[]'::jsonb)
                            FROM ccm.event_invitees i JOIN ccm.events e ON e.event_id = i.event_id
                           WHERE i.org_id = _org AND (i.contact_id = _contact OR i.email_norm = k.email_norm)),
    'poll_answers', (SELECT coalesce(jsonb_agg(jsonb_build_object('poll_id', p.poll_id, 'question', p.question,
                                                                  'answer', p.options->(a.option::int), 'at', a.at) ORDER BY a.at), '[]'::jsonb)
                       FROM ccm.poll_answers a JOIN ccm.polls p ON p.poll_id = a.poll_id
                      WHERE a.org_id = _org AND a.job_id = ANY (jobs)),
    'tracking_events', (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', t.kind, 'campaign_id', t.campaign_id,
                                                                     'message_id', t.message_id, 'at', t.at) ORDER BY t.at), '[]'::jsonb)
                          FROM ccm.tracking_events t WHERE t.org_id = _org AND t.job_id = ANY (jobs)),
    'tracking_opt_out', (SELECT min(o.at) FROM ccm.tracking_optouts o WHERE o.org_id = _org AND o.email_hash = h),
    'notes', (SELECT coalesce(jsonb_agg(jsonb_build_object('note_id', n.note_id, 'body', n.body, 'created_at', n.created_at,
                                                           'edited_at', n.edited_at) ORDER BY n.created_at), '[]'::jsonb)
                FROM ccm.contact_notes n WHERE n.org_id = _org AND n.contact_id = _contact),
    'segments', (SELECT coalesce(jsonb_agg(jsonb_build_object('segment_id', s.segment_id, 'computed_at', s.computed_at)), '[]'::jsonb)
                   FROM ccm.segment_snapshots s WHERE s.org_id = _org AND s.contact_id = _contact),
    'mail_lists', (SELECT coalesce(jsonb_agg(jsonb_build_object('list_id', m.list_id, 'added_at', m.added_at)), '[]'::jsonb)
                     FROM ccm.mail_list_members m WHERE m.org_id = _org AND m.email = k.email_norm),
    'data_subject_requests', (SELECT coalesce(jsonb_agg(jsonb_build_object('dsr_id', d.dsr_id, 'kind', d.kind, 'status', d.status,
                                                                           'received_at', d.received_at, 'completed_at', d.completed_at)
                                                        ORDER BY d.received_at), '[]'::jsonb)
                                FROM ccm.dsr_requests d WHERE d.org_id = _org AND d.subject_hash = h));
END $f$;

-- Messungs-Einwilligung als eigener Zweck (additiv; bestehende Funktionen werten weiter nur 'marketing' aus)
ALTER TABLE ccm.consents DROP CONSTRAINT IF EXISTS consents_purpose_check;
ALTER TABLE ccm.consents ADD CONSTRAINT consents_purpose_check CHECK (purpose IN ('marketing','tracking'));

-- Minimierter Einwilligungsnachweis nach Löschung eines Kontakts (Vergessen/Löschen): Adress-Hash, Zeitpunkt, Methode,
-- Textversion, Herkunft – keine Adresse, keine Namen. Aufbewahrung mindestens 1 Jahr (retention_catalog 'consent_evidence'),
-- danach löscht ccm.legal_worker_round.
CREATE TABLE IF NOT EXISTS ccm.consent_evidence_archive (
  id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email_hash bytea NOT NULL,
  purpose text NOT NULL, status text NOT NULL, method text NOT NULL, text_version text,
  source text, evidence_hash text,
  at timestamptz NOT NULL,
  archived_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS consent_evidence_archive_hash ON ccm.consent_evidence_archive(org_id, email_hash);
CREATE INDEX IF NOT EXISTS consent_evidence_archive_at ON ccm.consent_evidence_archive(archived_at);

-- Am Kontakt (BEFORE DELETE): die Einwilligungen werden danach per ON DELETE CASCADE gelöscht; dann ist die Adresse nicht mehr lesbar.
CREATE OR REPLACE FUNCTION ccm.consents_archive() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  INSERT INTO ccm.consent_evidence_archive(org_id, email_hash, purpose, status, method, text_version, source, evidence_hash, at)
  SELECT k.org_id, ccm.email_hash(OLD.org_id, OLD.email_norm), k.purpose, k.status, k.method, k.text_version,
         left(k.evidence->>'source', 100), left(k.evidence->>'evidence_hash', 128), k.at
    FROM ccm.consents k WHERE k.contact_id = OLD.contact_id;
  RETURN OLD;
END $f$;
DROP TRIGGER IF EXISTS consents_archive ON ccm.contacts;
CREATE TRIGGER consents_archive BEFORE DELETE ON ccm.contacts FOR EACH ROW EXECUTE FUNCTION ccm.consents_archive();

-- Manuelle Einwilligung mit strukturiertem Nachweis (Quelle, Datum, Formular-/Textversion, Nachweis-Hash); als „ohne DOI“
-- gekennzeichnet. Zweck marketing oder tracking. Abmeldungen hebt sie nicht auf (consents_guard, 050).
CREATE OR REPLACE FUNCTION ccm.privacy_record_consent(_org text, _contact uuid, _purpose text, _status text, _at timestamptz,
                                                      _text_version text, _source text, _evidence_hash text, _note text,
                                                      _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cid uuid; m text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact) THEN PERFORM ccm.fail('not_found'); END IF;
  IF _purpose NOT IN ('marketing','tracking') OR _status NOT IN ('granted','withdrawn') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"purpose": "invalid"}}');
  END IF;
  m := CASE WHEN _status = 'granted' THEN 'form' ELSE 'manual_withdrawal' END;
  INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, ip_prefix, evidence)
  VALUES (_org, _contact, _purpose, _status, least(coalesce(_at, now()), now()), m, _text_version, NULL,
          jsonb_build_object('structured', true, 'without_doi', _status = 'granted', 'source', _source,
                             'evidence_hash', _evidence_hash, 'note', _note, 'recorded_by', _user::text))
  RETURNING consent_id INTO cid;
  PERFORM ccm.log(_org, _user, NULL, 'consent.recorded_structured', 'contact', _contact::text,
                  jsonb_build_object('purpose', _purpose, 'status', _status, 'consent_id', cid), _ip);
  RETURN jsonb_build_object('consent_id', cid, 'purpose', _purpose, 'status', _status, 'method', m, 'without_doi', _status = 'granted');
END $f$;

-- Statistik der Einwilligungen nach Nachweisart (jüngste je Kontakt und Zweck); manuelle = „ohne DOI“
CREATE OR REPLACE FUNCTION ccm.privacy_consent_stats(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT CASE WHEN NOT ccm.org_guard(_org) THEN NULL ELSE coalesce(jsonb_agg(jsonb_build_object(
           'purpose', purpose, 'status', status, 'method', method, 'without_doi', without_doi, 'contacts', n)
           ORDER BY purpose, status, method), '[]'::jsonb) END
    FROM (SELECT purpose, status, method, (status = 'granted' AND method <> 'double_opt_in') AS without_doi, count(*) AS n
            FROM (SELECT DISTINCT ON (k.contact_id, k.purpose) k.purpose, k.status, k.method
                    FROM ccm.consents k WHERE k.org_id = _org ORDER BY k.contact_id, k.purpose, k.at DESC, k.consent_id DESC) x
           GROUP BY 1, 2, 3, 4) y $f$;

-- Keine neue Automation für eingeschränkte Kontakte (stilles Überspringen; Erkennung läuft weiter)
CREATE OR REPLACE FUNCTION ccm.automation_runs_restricted() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.contacts WHERE contact_id = NEW.contact_id AND processing_restricted) THEN RETURN NULL; END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS automation_runs_restricted ON ccm.automation_runs;
CREATE TRIGGER automation_runs_restricted BEFORE INSERT ON ccm.automation_runs
  FOR EACH ROW EXECUTE FUNCTION ccm.automation_runs_restricted();

-- Die Sperre einer Einschränkung kann nicht über die Sperrliste aufgehoben werden, solange die Einschränkung gilt
-- Bewusst ohne SECURITY DEFINER: current_user ist ccm_app bei direktem Löschen über die API, ccm_owner innerhalb von
-- ccm.privacy_restrict (Aufhebung der Einschränkung).
CREATE OR REPLACE FUNCTION ccm.suppressions_restriction_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF OLD.source_event = 'dsr_restriction' AND session_user = 'ccm_app' AND current_user <> 'ccm_owner'
     AND EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.org_id = OLD.org_id AND c.processing_restricted
                                              AND ccm.email_hash(c.org_id, c.email_norm) = OLD.email_hash) THEN
    RAISE EXCEPTION 'ccm:suppression_not_removable' USING DETAIL = '{"reason": "processing_restricted"}';   -- wie ccm.fail (ccm_app darf fail nicht ausführen)
  END IF;
  RETURN OLD;
END $f$;
DROP TRIGGER IF EXISTS suppressions_restriction_guard ON ccm.suppressions;
CREATE TRIGGER suppressions_restriction_guard BEFORE DELETE ON ccm.suppressions
  FOR EACH ROW EXECUTE FUNCTION ccm.suppressions_restriction_guard();

-- KI: eingeschränkte Personen dürfen nicht an den KI-Anbieter gehen (Prüfung für r_ai, Patch docs/patches/legal-ai-restricted.patch)
CREATE OR REPLACE FUNCTION ccm.privacy_ai_blocked(_org text, _emails text[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ccm.org_guard(_org) AND EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.org_id = _org AND c.processing_restricted
                                            AND c.email_norm = ANY (ARRAY(SELECT lower(btrim(x)) FROM unnest(_emails) x))) $f$;

-- Versionen der Einwilligungstexte (Nachweis des Wortlauts zu consents.text_version), nur ergänzen
CREATE TABLE IF NOT EXISTS ccm.consent_text_versions (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  purpose text NOT NULL DEFAULT 'marketing' CHECK (purpose IN ('marketing','tracking')),
  version text NOT NULL CHECK (version ~ '^[A-Za-z0-9._-]{1,40}$'),
  locale text NOT NULL CHECK (locale IN ('de','en','vi')),
  text_body text NOT NULL CHECK (length(btrim(text_body)) BETWEEN 10 AND 10000),
  sha256 text NOT NULL,
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, purpose, version, locale));
DROP TRIGGER IF EXISTS consent_text_versions_ro ON ccm.consent_text_versions;
CREATE TRIGGER consent_text_versions_ro BEFORE UPDATE OR DELETE ON ccm.consent_text_versions
  FOR EACH ROW EXECUTE FUNCTION ccm.legal_append_only();

-- =====================================================================================================
-- 8  Aufbewahrung: Katalog (Bericht; Löschjobs bestehen in w_saas/w_tracking/w_mailbox, hier nicht gedoppelt)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.retention_catalog (
  data_kind text PRIMARY KEY CHECK (data_kind ~ '^[a-z][a-z0-9_]{1,39}$'),
  title_de text NOT NULL, title_en text NOT NULL,
  rule text NOT NULL CHECK (length(rule) <= 300),
  default_days int CHECK (default_days > 0),
  org_setting text,              -- Schlüssel in /api/org/retention bzw. /api/org/security, falls je Organisation einstellbar
  job text,                      -- ausführende Worker-Runde
  last_run_at timestamptz);
INSERT INTO ccm.retention_catalog(data_kind, title_de, title_en, rule, default_days, org_setting, job) VALUES
  ('mail_trash', 'Papierkorb Postfach', 'Mailbox trash', 'endgültig löschen nach trash_days', 30, 'trash_days', 'w_mailbox (ccm.mailbox_purge_due)'),
  ('mail_history', 'Unterhaltungen und Nachrichten', 'Conversations and messages', 'Archiv/Papierkorb nach mail_years (delete_after)', NULL, 'mail_years', 'w_saas.retention_round'),
  ('campaign_content', 'Kampagneninhalte', 'Campaign content', 'Inhalte leeren nach campaign_years (delete_after)', NULL, 'campaign_years', 'w_saas.retention_round'),
  ('tracking_raw', 'Rohereignisse Öffnungen/Klicks', 'Raw open/click events', 'löschen nach 90 Tagen', 90, NULL, 'w_tracking'),
  ('signups', 'Registrierungen', 'Sign-ups', 'personenbezogene Angaben nach Bestätigung, Eintrag nach 30 Tagen', 30, NULL, 'w_saas'),
  ('dsr_subject', 'Adresse in Betroffenenanfragen', 'Address in data subject requests', 'verschlüsselte Adresse 3 Jahre nach Abschluss löschen (Hash bleibt)', 1095, NULL, 'w_legal'),
  ('suppressions', 'Sperrliste (Hash)', 'Suppression list (hash)', 'unbegrenzt (Nachweis des Widerspruchs)', NULL, NULL, NULL),
  ('audit', 'Protokoll (Hash-Kette)', 'Audit log (hash chain)', 'Mindestaufbewahrung audit_retention_days (365–3650); Hash-Kette wird nicht gelöscht – Frist damit stets erfüllt', NULL, 'audit_retention_days', NULL),
  ('consent_evidence', 'Einwilligungsnachweis nach Löschung (Hash)', 'Consent evidence after deletion (hash)', 'minimierter Nachweis 1 Jahr nach Löschung des Kontakts, dann löschen', 365, NULL, 'w_legal'),
  ('legal_evidence', 'Annahmen und Verträge', 'Acceptances and contracts', 'unbegrenzt (Vertragsnachweis, Rechtsprüfung offen)', NULL, NULL, NULL)
ON CONFLICT (data_kind) DO NOTHING;

-- =====================================================================================================
-- 9  Sicherheitsvorfälle (nur Datenstruktur und Fristen; KEIN Versand an Kunden)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.security_incidents (
  incident_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 3 AND 200),
  description text CHECK (length(description) <= 10000),          -- intern, nie an Mandanten
  severity text NOT NULL DEFAULT 'medium' CHECK (severity IN ('low','medium','high','critical')),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','assessing','contained','closed')),
  categories text[] NOT NULL DEFAULT '{}' CHECK (cardinality(categories) <= 20),
  affected_orgs text[] NOT NULL DEFAULT '{}' CHECK (cardinality(affected_orgs) <= 10000),
  jurisdictions text[] NOT NULL DEFAULT '{eu}' CHECK (jurisdictions <@ ARRAY['eu','vn','other']),
  risk text NOT NULL DEFAULT 'unknown' CHECK (risk IN ('unknown','none','low','risk','high_risk')),
  detected_at timestamptz NOT NULL,
  assessed_at timestamptz,
  authority_deadline_at timestamptz NOT NULL,                     -- DSGVO Art. 33 / Vietnam: 72 h ab Kenntnis
  authority_notified_at timestamptz,
  customers_notified_at timestamptz,                              -- Zeitpunkt der (manuellen) Kundenmeldung
  customer_notice text CHECK (length(customer_notice) <= 5000),
  notice_released_at timestamptz, notice_released_by text,
  report_warned_at timestamptz,
  created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- 10  Freigabe inhaltlicher Support-Zugriff (Zustimmung der Organisation, befristet)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.support_access_grants (
  grant_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  scope text NOT NULL DEFAULT 'content' CHECK (scope IN ('content')),
  reason text NOT NULL CHECK (length(btrim(reason)) BETWEEN 5 AND 500),
  granted_by uuid NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(),
  valid_until timestamptz NOT NULL,
  revoked_by uuid, revoked_at timestamptz,
  CHECK (valid_until > granted_at AND valid_until <= granted_at + interval '7 days'));
CREATE INDEX IF NOT EXISTS support_access_grants_org ON ccm.support_access_grants(org_id, granted_at DESC);

CREATE OR REPLACE FUNCTION ccm.support_content_access_allowed(_org text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.support_access_grants WHERE org_id = _org AND revoked_at IS NULL AND valid_until > now()) $f$;

-- =====================================================================================================
-- 11  Mandantensicht: Vorfallmitteilungen, Betreiberzugriffe
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.legal_incident_notices(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('incident_id', i.incident_id, 'title', i.title, 'notice', i.customer_notice,
                                                       'categories', to_jsonb(i.categories), 'severity', i.severity, 'status', i.status,
                                                       'detected_at', i.detected_at, 'notice_released_at', i.notice_released_at)
                                    ORDER BY i.notice_released_at DESC), '[]'::jsonb)
            FROM ccm.security_incidents i WHERE _org = ANY (i.affected_orgs) AND i.notice_released_at IS NOT NULL);
END $f$;

-- Betreiberzugriffe auf die Organisation aus dem Protokoll: Zeitpunkt, Handlung, Ziel, Rolle, Grund – ohne Namen, ohne Inhalte
CREATE OR REPLACE FUNCTION ccm.legal_operator_access(_org text, _before bigint, _limit int) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := least(greatest(coalesce(_limit, 50), 1), 100);
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'at', a.at, 'action', a.action, 'target_type', a.target_type,
                                                       'target_id', a.target_id, 'operator_role', a.details->>'operator_role',
                                                       'reason', a.details->>'reason',
                                                       'kind', CASE WHEN a.action LIKE 'admin.view.%' THEN 'read' ELSE 'write' END)
                                    ORDER BY a.id DESC), '[]'::jsonb)
            FROM (SELECT * FROM ccm.audit
                   WHERE actor_label LIKE 'operator:%' AND details->>'org' = _org AND (_before IS NULL OR id < _before)
                   ORDER BY id DESC LIMIT n + 1) a);
END $f$;

-- =====================================================================================================
-- 12  Betreiberfunktionen (Muster 090: Token-Hash, op_auth, Pflichtgrund, op_log)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.legal_doc_row(d ccm.legal_documents, _body boolean) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('document_id', d.document_id, 'doc_key', d.doc_key, 'version', d.version, 'language', d.language,
           'title', d.title, 'sha256', d.sha256, 'status', d.status, 'valid_from', d.valid_from, 'replaces', d.replaces,
           'review_required', d.review_required, 'imported_by', d.imported_by, 'approved_by', d.approved_by,
           'approved_at', d.approved_at, 'published_by', d.published_by, 'published_at', d.published_at,
           'in_force_at', d.in_force_at, 'superseded_at', d.superseded_at, 'superseded_by', d.superseded_by,
           'archived_at', d.archived_at, 'status_reason', d.status_reason, 'created_at', d.created_at, 'updated_at', d.updated_at)
         || CASE WHEN _body THEN jsonb_build_object('body_markdown', d.body_markdown) ELSE '{}'::jsonb END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_documents(_tok bytea, _status text, _doc_key text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(ccm.legal_doc_row(d, false) ORDER BY d.doc_key, d.language, ccm.legal_semver(d.version) DESC), '[]'::jsonb)
    INTO out FROM ccm.legal_documents d
   WHERE (_status IS NULL OR d.status = _status) AND (_doc_key IS NULL OR d.doc_key = _doc_key);
  PERFORM ccm.op_log(op, 'view.legal_documents', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_document(_tok bytea, _id uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); d ccm.legal_documents;
BEGIN
  SELECT * INTO d FROM ccm.legal_documents WHERE document_id = _id;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'view.legal_document', NULL, 'legal_document', _id::text, '{}'::jsonb, NULL, _ip);
  RETURN ccm.legal_doc_row(d, true);
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_import(_tok bytea, _docs text[], _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); x text; res jsonb := '[]'::jsonb;
        r jsonb;
BEGIN
  IF coalesce(cardinality(_docs), 0) NOT BETWEEN 1 AND 50 THEN PERFORM ccm.fail('invalid', '{"fields": {"documents": "invalid"}}'); END IF;
  FOREACH x IN ARRAY _docs LOOP
    r := ccm.legal_doc_import(x, 'operator:' || op.display_name);
    res := res || r;
  END LOOP;
  PERFORM ccm.op_log(op, 'legal.import', NULL, 'legal_document', NULL,
                     jsonb_build_object('reason', rsn, 'result', (SELECT jsonb_agg(e - 'sha256') FROM jsonb_array_elements(res) e)), NULL, _ip);
  RETURN res;
END $f$;

-- Statuswechsel durch operator_admin. published verlangt confirm = 'PUBLISH <doc_key> <version> <language>'.
CREATE OR REPLACE FUNCTION ccm.admin_legal_document_status(_tok bytea, _id uuid, _status text, _reason text, _confirm text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); d ccm.legal_documents;
        who text := 'operator:' || op.display_name; exp text;
BEGIN
  SELECT * INTO d FROM ccm.legal_documents WHERE document_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _status IS NULL OR _status NOT IN ('draft','review','approved','published','in_force','superseded','archived') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"status": "invalid"}}');
  END IF;
  IF NOT ccm.legal_transition_ok(d.status, _status) THEN
    PERFORM ccm.fail('invalid_state', jsonb_build_object('from', d.status, 'to', _status));
  END IF;
  IF _status = 'published' THEN
    exp := 'PUBLISH ' || d.doc_key || ' ' || d.version || ' ' || d.language;
    IF _confirm IS DISTINCT FROM exp THEN PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', exp)); END IF;
  END IF;
  IF _status = 'in_force' AND d.valid_from IS NOT NULL AND d.valid_from > current_date THEN
    PERFORM ccm.fail('invalid_state', jsonb_build_object('reason', 'valid_from_in_future', 'valid_from', d.valid_from));
  END IF;
  UPDATE ccm.legal_documents SET status = _status, status_reason = rsn,
         approved_by = CASE WHEN _status = 'approved' THEN who WHEN _status IN ('draft','review') THEN NULL ELSE approved_by END,
         approved_at = CASE WHEN _status = 'approved' THEN now() WHEN _status IN ('draft','review') THEN NULL ELSE approved_at END,
         published_by = CASE WHEN _status = 'published' THEN who ELSE published_by END,
         published_at = CASE WHEN _status = 'published' THEN now() ELSE published_at END,
         in_force_at = CASE WHEN _status = 'in_force' THEN now() ELSE in_force_at END,
         superseded_at = CASE WHEN _status = 'superseded' THEN now() ELSE superseded_at END,
         archived_at = CASE WHEN _status = 'archived' THEN now() ELSE archived_at END
   WHERE document_id = _id RETURNING * INTO d;
  PERFORM ccm.op_log(op, 'legal.document_status', NULL, 'legal_document', _id::text,
                     jsonb_build_object('reason', rsn, 'doc_key', d.doc_key, 'version', d.version, 'language', d.language,
                                        'status', _status), NULL, _ip);
  RETURN ccm.legal_doc_row(d, false);
END $f$;

CREATE OR REPLACE FUNCTION ccm.legal_contract_row(c ccm.legal_contracts, _text boolean) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('contract_id', c.contract_id, 'org_id', c.org_id, 'kind', c.kind, 'language', c.language,
           'documents', c.documents, 'sha256', c.sha256, 'preview', c.preview, 'status', c.status,
           'signatory_name', c.signatory_name, 'signatory_title', c.signatory_title, 'signatory_email', c.signatory_email, 'created_by', c.created_by,
           'created_at', c.created_at, 'customer_signed_at', c.customer_signed_at, 'countersigned_by', c.countersigned_by,
           'countersigned_at', c.countersigned_at, 'terminated_at', c.terminated_at, 'termination_reason', c.termination_reason)
         || CASE WHEN _text THEN jsonb_build_object('rendered_text', c.rendered_text) ELSE '{}'::jsonb END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_contracts(_tok bytea, _org text, _status text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(ccm.legal_contract_row(c, false) ORDER BY c.created_at DESC), '[]'::jsonb) INTO out
    FROM (SELECT * FROM ccm.legal_contracts WHERE (_org IS NULL OR org_id = _org) AND (_status IS NULL OR status = _status)
           ORDER BY created_at DESC LIMIT 500) c;
  PERFORM ccm.op_log(op, 'view.legal_contracts', _org, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_contract(_tok bytea, _id uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); c ccm.legal_contracts;
BEGIN
  SELECT * INTO c FROM ccm.legal_contracts WHERE contract_id = _id;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'view.legal_contract', c.org_id, 'legal_contract', _id::text, '{}'::jsonb, NULL, _ip);
  RETURN ccm.legal_contract_row(c, true);
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_contract_sources(_tok bytea, _org text, _kind text, _lang text, _unpublished boolean, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true);
BEGIN
  RETURN ccm.legal_contract_sources_raw(_org, _kind, _lang, coalesce(_unpublished, false));
END $f$;

-- Vertragsentwurf durch den Betreiber (z. B. Vorbereitung für SheSlays). Nie unterzeichnet, nie gegengezeichnet.
CREATE OR REPLACE FUNCTION ccm.admin_legal_contract_insert(_tok bytea, _org text, _kind text, _lang text, _docs jsonb, _text text,
                                                           _sha text, _signatory text, _preview boolean, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); c ccm.legal_contracts;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  INSERT INTO ccm.legal_contracts(org_id, kind, language, documents, rendered_text, sha256, preview, signatory_name, created_by)
  VALUES (_org, _kind, _lang, _docs, _text, _sha, coalesce(_preview, false), _signatory, 'operator:' || op.display_name)
  RETURNING * INTO c;
  PERFORM ccm.op_log(op, 'legal.contract_drafted', _org, 'legal_contract', c.contract_id::text,
                     jsonb_build_object('reason', rsn, 'kind', _kind, 'preview', c.preview), jsonb_build_object('kind', _kind), _ip);
  RETURN ccm.legal_contract_row(c, false);
END $f$;

-- Gegenzeichnung: nur operator_admin, Pflichtgrund, confirm = 'COUNTERSIGN <contract_id>', nur aus signed_customer
CREATE OR REPLACE FUNCTION ccm.admin_legal_countersign(_tok bytea, _id uuid, _signatory text, _confirm text, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); c ccm.legal_contracts;
        who text := ccm.op_text(_signatory, 2, 120, 'signatory_name');
BEGIN
  SELECT * INTO c FROM ccm.legal_contracts WHERE contract_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF c.status <> 'signed_customer' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status)); END IF;
  IF _confirm IS DISTINCT FROM 'COUNTERSIGN ' || _id::text THEN
    PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'COUNTERSIGN ' || _id::text));
  END IF;
  UPDATE ccm.legal_contracts SET status = 'countersigned', countersigned_by = who || ' (operator:' || op.display_name || ')',
         countersigned_at = now() WHERE contract_id = _id RETURNING * INTO c;
  PERFORM ccm.op_log(op, 'legal.contract_countersigned', c.org_id, 'legal_contract', _id::text,
                     jsonb_build_object('reason', rsn, 'kind', c.kind), jsonb_build_object('kind', c.kind), _ip);
  RETURN ccm.legal_contract_row(c, false);
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_terminate(_tok bytea, _id uuid, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); c ccm.legal_contracts;
BEGIN
  SELECT * INTO c FROM ccm.legal_contracts WHERE contract_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF c.status NOT IN ('draft','signed_customer','countersigned') THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', c.status)); END IF;
  UPDATE ccm.legal_contracts SET status = 'terminated', terminated_by = 'operator:' || op.display_name, terminated_at = now(),
         termination_reason = rsn WHERE contract_id = _id RETURNING * INTO c;
  PERFORM ccm.op_log(op, 'legal.contract_terminated', c.org_id, 'legal_contract', _id::text,
                     jsonb_build_object('reason', rsn, 'kind', c.kind), jsonb_build_object('kind', c.kind), _ip);
  RETURN ccm.legal_contract_row(c, false);
END $f$;

CREATE OR REPLACE FUNCTION ccm.legal_term_row(t ccm.legal_org_terms) RETURNS jsonb LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('term_id', t.term_id, 'org_id', t.org_id, 'kind', t.kind, 'applies_to', t.applies_to, 'title', t.title,
           'version', t.version, 'sha256', t.sha256, 'status', t.status, 'has_pdf', t.pdf IS NOT NULL,
           'pdf_bytes', octet_length(t.pdf), 'body_markdown', t.body_markdown, 'created_by', t.created_by,
           'approved_by', t.approved_by, 'approved_at', t.approved_at,
           'published_by', t.published_by, 'published_at', t.published_at, 'created_at', t.created_at) $f$;

-- Rechtlicher Status je Organisation (Betreiberansicht)
CREATE OR REPLACE FUNCTION ccm.legal_org_view(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'org_id', o.org_id, 'display_name', o.display_name, 'plan_id', o.plan_id, 'status', o.status,
    'sending_mode', o.sending_mode, 'marketing_enabled', o.marketing_enabled,
    'legal_info_complete', o.legal_name IS NOT NULL AND o.legal_address IS NOT NULL AND o.legal_email IS NOT NULL,
    'legal', ccm.legal_status_raw(o.org_id),
    'acceptances', (SELECT coalesce(jsonb_agg(jsonb_build_object('doc_key', a.doc_key, 'version', a.version, 'language', a.language,
                                                                 'method', a.method, 'signer_role', a.signer_role,
                                                                 'accepted_at', a.accepted_at) ORDER BY a.accepted_at DESC), '[]'::jsonb)
                      FROM ccm.legal_acceptances a WHERE a.org_id = o.org_id),
    'contracts', (SELECT coalesce(jsonb_agg(ccm.legal_contract_row(c, false) ORDER BY c.created_at DESC), '[]'::jsonb)
                    FROM ccm.legal_contracts c WHERE c.org_id = o.org_id),
    'terms', (SELECT coalesce(jsonb_agg(ccm.legal_term_row(t) - 'body_markdown' ORDER BY t.created_at DESC), '[]'::jsonb)
                FROM ccm.legal_org_terms t WHERE t.org_id = o.org_id),
    'dsr', jsonb_build_object('open', (SELECT count(*) FROM ccm.dsr_requests WHERE org_id = o.org_id AND status IN ('open','in_progress')),
                              'overdue', (SELECT count(*) FROM ccm.dsr_requests WHERE org_id = o.org_id
                                                                     AND status IN ('open','in_progress') AND due_at < now())),
    'support_content_access', ccm.support_content_access_allowed(o.org_id),
    'pending_deletion_request', EXISTS (SELECT 1 FROM ccm.change_requests WHERE org_id = o.org_id AND kind = 'org_deletion'
                                                                         AND status = 'pending'))
  FROM ccm.orgs o WHERE o.org_id = _org $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_orgs(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', o.org_id, 'display_name', o.display_name, 'plan_id', o.plan_id,
                                               'status', o.status, 'sending_mode', o.sending_mode,
                                               'marketing_enabled', o.marketing_enabled,
                                               'legal_ready', (s.st->>'ready')::boolean, 'missing', s.st->'missing')
                            ORDER BY o.org_id), '[]'::jsonb) INTO out
    FROM ccm.orgs o, LATERAL (SELECT ccm.legal_status_raw(o.org_id) AS st) s WHERE o.status <> 'ended';
  PERFORM ccm.op_log(op, 'view.legal_orgs', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_org(_tok bytea, _org text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb := ccm.legal_org_view(_org);
BEGIN
  IF out IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'view.legal_org', _org, 'org', _org, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Individuelle Bedingungen anlegen (immer draft)
CREATE OR REPLACE FUNCTION ccm.admin_legal_term_create(_tok bytea, _org text, _d jsonb, _pdf bytea, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); t ccm.legal_org_terms;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  INSERT INTO ccm.legal_org_terms(org_id, kind, applies_to, title, version, body_markdown, pdf, created_by)
  VALUES (_org, _d->>'kind', coalesce(_d->>'applies_to', 'any'), btrim(_d->>'title'), _d->>'version', _d->>'body_markdown', _pdf,
          'operator:' || op.display_name)
  RETURNING * INTO t;
  PERFORM ccm.op_log(op, 'legal.term_created', _org, 'legal_term', t.term_id::text,
                     jsonb_build_object('reason', rsn, 'kind', t.kind, 'version', t.version), NULL, _ip);
  RETURN ccm.legal_term_row(t) - 'body_markdown';
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_term_status(_tok bytea, _id uuid, _status text, _reason text, _confirm text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); t ccm.legal_org_terms;
        who text := 'operator:' || op.display_name;
BEGIN
  SELECT * INTO t FROM ccm.legal_org_terms WHERE term_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _status IS NULL OR NOT ccm.legal_transition_ok(t.status, _status) THEN
    PERFORM ccm.fail('invalid_state', jsonb_build_object('from', t.status, 'to', _status));
  END IF;
  IF _status = 'published' AND _confirm IS DISTINCT FROM 'PUBLISH ' || _id::text THEN
    PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'PUBLISH ' || _id::text));
  END IF;
  UPDATE ccm.legal_org_terms SET status = _status, status_reason = rsn,
         approved_by = CASE WHEN _status = 'approved' THEN who WHEN _status IN ('draft','review') THEN NULL ELSE approved_by END,
         approved_at = CASE WHEN _status = 'approved' THEN now() WHEN _status IN ('draft','review') THEN NULL ELSE approved_at END,
         published_by = CASE WHEN _status = 'published' THEN who ELSE published_by END,
         published_at = CASE WHEN _status = 'published' THEN now() ELSE published_at END
   WHERE term_id = _id RETURNING * INTO t;
  PERFORM ccm.op_log(op, 'legal.term_status', t.org_id, 'legal_term', _id::text,
                     jsonb_build_object('reason', rsn, 'status', _status), CASE WHEN _status = 'published'
                     THEN jsonb_build_object('kind', t.kind, 'status', _status) END, _ip);
  RETURN ccm.legal_term_row(t) - 'body_markdown';
END $f$;

-- Unterauftragsverarbeiter
CREATE OR REPLACE FUNCTION ccm.legal_subprocessor_row(s ccm.legal_subprocessors) RETURNS jsonb LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT jsonb_build_object('subprocessor_id', s.subprocessor_id, 'name', s.name, 'purpose', s.purpose,
           'data_categories', to_jsonb(s.data_categories), 'locations', to_jsonb(s.locations), 'legal_basis', s.legal_basis,
           'transfer_mechanism', s.transfer_mechanism, 'status', s.status, 'valid_from', s.valid_from, 'version', s.version,
           'updated_by', s.updated_by, 'updated_at', s.updated_at) $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_subprocessors(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  out := jsonb_build_object(
    'items', (SELECT coalesce(jsonb_agg(ccm.legal_subprocessor_row(s) ORDER BY s.name), '[]'::jsonb) FROM ccm.legal_subprocessors s),
    'lists', (SELECT coalesce(jsonb_agg(jsonb_build_object('list_version', l.list_version, 'sha256', l.sha256, 'valid_from', l.valid_from,
                                                           'published_by', l.published_by, 'published_at', l.published_at,
                                                           'entries', jsonb_array_length(l.snapshot)) ORDER BY l.list_version DESC), '[]'::jsonb)
                FROM ccm.legal_subprocessor_lists l),
    'history', (SELECT coalesce(jsonb_agg(jsonb_build_object('subprocessor_id', h.subprocessor_id, 'version', h.version,
                                                             'changed_by', h.changed_by, 'reason', h.reason, 'changed_at', h.changed_at,
                                                             'status', h.snapshot->>'status') ORDER BY h.changed_at DESC), '[]'::jsonb)
                  FROM (SELECT * FROM ccm.legal_subprocessor_history ORDER BY changed_at DESC LIMIT 200) h));
  PERFORM ccm.op_log(op, 'view.legal_subprocessors', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_subprocessor_put(_tok bytea, _id uuid, _d jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); s ccm.legal_subprocessors;
        d jsonb := coalesce(_d, '{}'::jsonb);
BEGIN
  PERFORM set_config('ccm.actor', 'operator:' || op.display_name, true);
  PERFORM set_config('ccm.reason', rsn, true);
  IF _id IS NULL THEN
    INSERT INTO ccm.legal_subprocessors(name, purpose, data_categories, locations, legal_basis, transfer_mechanism, status, valid_from)
    VALUES (btrim(d->>'name'), btrim(d->>'purpose'),
            coalesce(ARRAY(SELECT jsonb_array_elements_text(d->'data_categories')), '{}'),
            coalesce(ARRAY(SELECT jsonb_array_elements_text(d->'locations')), '{}'),
            d->>'legal_basis', d->>'transfer_mechanism', coalesce(d->>'status', 'planned'), (d->>'valid_from')::date)
    RETURNING * INTO s;
  ELSE
    SELECT * INTO s FROM ccm.legal_subprocessors WHERE subprocessor_id = _id FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    UPDATE ccm.legal_subprocessors SET
      name = CASE WHEN d ? 'name' THEN btrim(d->>'name') ELSE name END,
      purpose = CASE WHEN d ? 'purpose' THEN btrim(d->>'purpose') ELSE purpose END,
      data_categories = CASE WHEN d ? 'data_categories' THEN ARRAY(SELECT jsonb_array_elements_text(d->'data_categories')) ELSE data_categories END,
      locations = CASE WHEN d ? 'locations' THEN ARRAY(SELECT jsonb_array_elements_text(d->'locations')) ELSE locations END,
      legal_basis = CASE WHEN d ? 'legal_basis' THEN d->>'legal_basis' ELSE legal_basis END,
      transfer_mechanism = CASE WHEN d ? 'transfer_mechanism' THEN d->>'transfer_mechanism' ELSE transfer_mechanism END,
      status = CASE WHEN d ? 'status' THEN d->>'status' ELSE status END,
      valid_from = CASE WHEN d ? 'valid_from' THEN (d->>'valid_from')::date ELSE valid_from END
     WHERE subprocessor_id = _id RETURNING * INTO s;
  END IF;
  PERFORM ccm.op_log(op, 'legal.subprocessor_saved', NULL, 'legal_subprocessor', s.subprocessor_id::text,
                     jsonb_build_object('reason', rsn, 'version', s.version, 'status', s.status), NULL, _ip);
  RETURN ccm.legal_subprocessor_row(s);
END $f$;

-- Liste veröffentlichen: confirm = 'PUBLISH LIST <n>' (n = nächste Listenversion). Enthält aktive und vorgesehene Einträge.
CREATE OR REPLACE FUNCTION ccm.admin_legal_subprocessor_publish(_tok bytea, _valid_from date, _confirm text, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); n int; snap jsonb;
        l ccm.legal_subprocessor_lists;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('ccm.legal_subprocessor_lists'));
  n := coalesce((SELECT max(list_version) FROM ccm.legal_subprocessor_lists), 0) + 1;
  IF _confirm IS DISTINCT FROM 'PUBLISH LIST ' || n THEN
    PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'PUBLISH LIST ' || n));
  END IF;
  SELECT coalesce(jsonb_agg(ccm.legal_subprocessor_row(s) - 'updated_by' - 'updated_at' ORDER BY s.name, s.subprocessor_id), '[]'::jsonb)
    INTO snap FROM ccm.legal_subprocessors s WHERE s.status IN ('active','planned');
  IF jsonb_array_length(snap) = 0 THEN PERFORM ccm.fail('invalid_state', '{"reason": "empty_list"}'); END IF;
  INSERT INTO ccm.legal_subprocessor_lists(list_version, snapshot, sha256, valid_from, published_by, reason)
  VALUES (n, snap, encode(public.digest(convert_to(snap::text, 'UTF8'), 'sha256'), 'hex'), _valid_from, 'operator:' || op.display_name, rsn)
  RETURNING * INTO l;
  PERFORM ccm.op_log(op, 'legal.subprocessor_list_published', NULL, 'legal_subprocessor_list', n::text,
                     jsonb_build_object('reason', rsn, 'entries', jsonb_array_length(snap)), NULL, _ip);
  RETURN jsonb_build_object('list_version', l.list_version, 'sha256', l.sha256, 'valid_from', l.valid_from,
                            'published_at', l.published_at, 'entries', jsonb_array_length(l.snapshot));
END $f$;

-- Vorfälle
CREATE OR REPLACE FUNCTION ccm.legal_incident_row(i ccm.security_incidents) RETURNS jsonb LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT to_jsonb(i) - 'report_warned_at' || jsonb_build_object('authority_overdue', i.authority_notified_at IS NULL
                                                                   AND i.risk IN ('risk','high_risk','unknown') AND now() > i.authority_deadline_at) $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_incidents(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(ccm.legal_incident_row(i) ORDER BY i.detected_at DESC), '[]'::jsonb) INTO out
    FROM (SELECT * FROM ccm.security_incidents ORDER BY detected_at DESC LIMIT 500) i;
  PERFORM ccm.op_log(op, 'view.legal_incidents', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Anlegen (_id NULL) oder ändern. Felder: title, description, severity, status, categories, affected_orgs, jurisdictions, risk,
-- detected_at (nur beim Anlegen), assessed_at, authority_notified_at, customers_notified_at, customer_notice.
CREATE OR REPLACE FUNCTION ccm.admin_legal_incident_put(_tok bytea, _id uuid, _d jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); i ccm.security_incidents;
        d jsonb := coalesce(_d, '{}'::jsonb); det timestamptz;
BEGIN
  IF d ? 'affected_orgs' AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(d->'affected_orgs') x
                                      WHERE NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = x)) THEN
    PERFORM ccm.fail('invalid', '{"fields": {"affected_orgs": "invalid"}}');
  END IF;
  IF _id IS NULL THEN
    det := coalesce((d->>'detected_at')::timestamptz, now());
    INSERT INTO ccm.security_incidents(title, description, severity, status, categories, affected_orgs, jurisdictions, risk, detected_at,
                                       authority_deadline_at, customer_notice, created_by)
    VALUES (btrim(d->>'title'), d->>'description', coalesce(d->>'severity', 'medium'), coalesce(d->>'status', 'open'),
            coalesce(ARRAY(SELECT jsonb_array_elements_text(d->'categories')), '{}'),
            coalesce(ARRAY(SELECT jsonb_array_elements_text(d->'affected_orgs')), '{}'),
            coalesce(nullif(ARRAY(SELECT jsonb_array_elements_text(d->'jurisdictions')), '{}'), '{eu}'),
            coalesce(d->>'risk', 'unknown'), det, det + interval '72 hours', nullif(btrim(d->>'customer_notice'), ''),
            'operator:' || op.display_name)
    RETURNING * INTO i;
  ELSE
    SELECT * INTO i FROM ccm.security_incidents WHERE incident_id = _id FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    IF i.notice_released_at IS NOT NULL AND d ? 'customer_notice' AND d->>'customer_notice' IS DISTINCT FROM i.customer_notice THEN
      PERFORM ccm.fail('invalid_state', '{"reason": "notice_released"}');
    END IF;
    UPDATE ccm.security_incidents SET
      title = CASE WHEN d ? 'title' THEN btrim(d->>'title') ELSE title END,
      description = CASE WHEN d ? 'description' THEN d->>'description' ELSE description END,
      severity = CASE WHEN d ? 'severity' THEN d->>'severity' ELSE severity END,
      status = CASE WHEN d ? 'status' THEN d->>'status' ELSE status END,
      categories = CASE WHEN d ? 'categories' THEN ARRAY(SELECT jsonb_array_elements_text(d->'categories')) ELSE categories END,
      affected_orgs = CASE WHEN d ? 'affected_orgs' THEN ARRAY(SELECT jsonb_array_elements_text(d->'affected_orgs')) ELSE affected_orgs END,
      jurisdictions = CASE WHEN d ? 'jurisdictions' THEN ARRAY(SELECT jsonb_array_elements_text(d->'jurisdictions')) ELSE jurisdictions END,
      risk = CASE WHEN d ? 'risk' THEN d->>'risk' ELSE risk END,
      assessed_at = CASE WHEN d ? 'assessed_at' THEN (d->>'assessed_at')::timestamptz ELSE assessed_at END,
      authority_notified_at = CASE WHEN d ? 'authority_notified_at' THEN (d->>'authority_notified_at')::timestamptz ELSE authority_notified_at END,
      customers_notified_at = CASE WHEN d ? 'customers_notified_at' THEN (d->>'customers_notified_at')::timestamptz ELSE customers_notified_at END,
      customer_notice = CASE WHEN d ? 'customer_notice' THEN d->>'customer_notice' ELSE customer_notice END,
      updated_at = now()
     WHERE incident_id = _id RETURNING * INTO i;
  END IF;
  PERFORM ccm.op_log(op, CASE WHEN _id IS NULL THEN 'legal.incident_created' ELSE 'legal.incident_updated' END, NULL, 'incident',
                     i.incident_id::text, jsonb_build_object('reason', rsn, 'severity', i.severity, 'status', i.status,
                                                             'affected_orgs', cardinality(i.affected_orgs)), NULL, _ip);
  RETURN ccm.legal_incident_row(i);
END $f$;

-- Mitteilung für betroffene Mandanten freigeben (nur Anzeige in der App; KEIN Versand). confirm = 'NOTICE <incident_id>'.
CREATE OR REPLACE FUNCTION ccm.admin_legal_incident_notice(_tok bytea, _id uuid, _confirm text, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); i ccm.security_incidents; x text;
BEGIN
  SELECT * INTO i FROM ccm.security_incidents WHERE incident_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF coalesce(btrim(i.customer_notice), '') = '' OR cardinality(i.affected_orgs) = 0 THEN
    PERFORM ccm.fail('invalid_state', '{"reason": "notice_or_orgs_missing"}');
  END IF;
  IF i.notice_released_at IS NOT NULL THEN PERFORM ccm.fail('invalid_state', '{"reason": "already_released"}'); END IF;
  IF _confirm IS DISTINCT FROM 'NOTICE ' || _id::text THEN
    PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('expected', 'NOTICE ' || _id::text));
  END IF;
  UPDATE ccm.security_incidents SET notice_released_at = now(), notice_released_by = 'operator:' || op.display_name, updated_at = now()
   WHERE incident_id = _id RETURNING * INTO i;
  PERFORM ccm.op_log(op, 'legal.incident_notice_released', NULL, 'incident', _id::text,
                     jsonb_build_object('reason', rsn, 'affected_orgs', cardinality(i.affected_orgs)), NULL, _ip);
  FOREACH x IN ARRAY i.affected_orgs LOOP
    PERFORM ccm.log(x, NULL, 'operator', 'incident.notice_released', 'incident', _id::text, '{"console": true}'::jsonb, NULL);
  END LOOP;
  RETURN ccm.legal_incident_row(i);
END $f$;

-- Betroffenenanfragen: Übersicht ohne Adressen
CREATE OR REPLACE FUNCTION ccm.admin_legal_dsr(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  out := jsonb_build_object(
    'deadlines', (SELECT coalesce(jsonb_agg(jsonb_build_object('jurisdiction', jurisdiction, 'days', days, 'note', note,
                                                               'updated_by', updated_by, 'updated_at', updated_at) ORDER BY jurisdiction), '[]'::jsonb)
                    FROM ccm.dsr_deadlines),
    'orgs', (SELECT coalesce(jsonb_agg(jsonb_build_object('org_id', org_id, 'open', o, 'overdue', ov, 'next_due_at', nd) ORDER BY org_id), '[]'::jsonb)
               FROM (SELECT org_id, count(*) FILTER (WHERE status IN ('open','in_progress')) o,
                            count(*) FILTER (WHERE status IN ('open','in_progress') AND due_at < now()) ov,
                            min(due_at) FILTER (WHERE status IN ('open','in_progress')) nd
                       FROM ccm.dsr_requests GROUP BY org_id) x));
  PERFORM ccm.op_log(op, 'view.legal_dsr', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_legal_dsr_deadline(_tok bytea, _jur text, _days int, _note text, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); r ccm.dsr_deadlines;
BEGIN
  IF _jur IS NULL OR _jur !~ '^[a-z]{2,10}$' THEN PERFORM ccm.fail('not_found'); END IF;
  IF _days IS NULL OR _days NOT BETWEEN 1 AND 90 THEN PERFORM ccm.fail('invalid', '{"fields": {"days": "invalid"}}'); END IF;
  INSERT INTO ccm.dsr_deadlines(jurisdiction, days, note, updated_by) VALUES (_jur, _days, _note, 'operator:' || op.display_name)
  ON CONFLICT (jurisdiction) DO UPDATE SET days = excluded.days, note = coalesce(excluded.note, ccm.dsr_deadlines.note),
                                          updated_by = excluded.updated_by, updated_at = now()
  RETURNING * INTO r;
  PERFORM ccm.op_log(op, 'legal.dsr_deadline', NULL, 'dsr_deadline', _jur, jsonb_build_object('reason', rsn, 'days', _days), NULL, _ip);
  RETURN jsonb_build_object('jurisdiction', r.jurisdiction, 'days', r.days, 'note', r.note, 'updated_by', r.updated_by,
                            'updated_at', r.updated_at);
END $f$;

-- Vertragsangaben je Organisation lesen (_fields NULL) oder ersetzen (Betreiber; Schreiben nur operator_admin mit Grund)
CREATE OR REPLACE FUNCTION ccm.admin_legal_contract_fields(_tok bytea, _org text, _fields jsonb, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, _fields IS NOT NULL); rsn text; f ccm.legal_contract_fields;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  IF _fields IS NOT NULL THEN
    rsn := ccm.op_text(_reason, 5, 500, 'reason');
    INSERT INTO ccm.legal_contract_fields(org_id, fields, updated_by) VALUES (_org, _fields, 'operator:' || op.display_name)
    ON CONFLICT (org_id) DO UPDATE SET fields = excluded.fields, updated_by = excluded.updated_by, updated_at = now();
    PERFORM ccm.op_log(op, 'legal.contract_fields', _org, 'org', _org,
                       jsonb_build_object('reason', rsn, 'keys', (SELECT jsonb_agg(k ORDER BY k) FROM jsonb_object_keys(_fields) k)), NULL, _ip);
  ELSE
    PERFORM ccm.op_log(op, 'view.legal_contract_fields', _org, 'org', _org, '{}'::jsonb, NULL, _ip);
  END IF;
  SELECT * INTO f FROM ccm.legal_contract_fields WHERE org_id = _org;
  RETURN jsonb_build_object('org_id', _org, 'fields', coalesce(f.fields, '{}'::jsonb), 'updated_by', f.updated_by, 'updated_at', f.updated_at);
END $f$;

-- =====================================================================================================
-- 13  Worker: Inkrafttreten/Ablösung zum Datum, Fristen, Aufbewahrung der DSR-Adressen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.legal_worker_round() RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.legal_documents; n_force int := 0; n_sup int := 0; n_warn int := 0; n_over int := 0; n_inc int := 0; n_ret int := 0; n_ce int := 0;
        r record; days int;
BEGIN
  -- nur bereits veröffentlichte Versionen; nie draft/review/approved
  FOR d IN SELECT * FROM ccm.legal_documents WHERE status = 'published' AND coalesce(valid_from, current_date) <= current_date
            ORDER BY doc_key, language, ccm.legal_semver(version) FOR UPDATE SKIP LOCKED LOOP
    UPDATE ccm.legal_documents SET status = 'in_force', in_force_at = now(), status_reason = 'worker: valid_from erreicht'
     WHERE document_id = d.document_id;
    n_force := n_force + 1;
    UPDATE ccm.legal_documents SET status = 'superseded', superseded_at = now(), superseded_by = d.document_id,
           status_reason = 'worker: abgelöst durch ' || d.version
     WHERE doc_key = d.doc_key AND language = d.language AND status = 'in_force' AND document_id <> d.document_id
       AND ccm.legal_semver(version) < ccm.legal_semver(d.version);
    GET DIAGNOSTICS days = ROW_COUNT;
    n_sup := n_sup + days;
    PERFORM ccm.log(NULL, NULL, 'worker', 'legal.document_in_force', 'legal_document', d.document_id::text,
                    jsonb_build_object('doc_key', d.doc_key, 'version', d.version, 'language', d.language, 'superseded', days), NULL);
  END LOOP;
  FOR r IN UPDATE ccm.dsr_requests SET warned_at = now()
            WHERE status IN ('open','in_progress') AND warned_at IS NULL AND due_at < now() + interval '7 days' AND due_at >= now()
            RETURNING org_id LOOP
    n_warn := n_warn + 1;
    PERFORM ccm.ops_event('privacy', 'dsr_due_soon', r.org_id, 'warn');
  END LOOP;
  FOR r IN UPDATE ccm.dsr_requests SET overdue_flagged_at = now()
            WHERE status IN ('open','in_progress') AND overdue_flagged_at IS NULL AND due_at < now()
            RETURNING org_id LOOP
    n_over := n_over + 1;
    PERFORM ccm.ops_event('privacy', 'dsr_overdue', r.org_id, 'error');
  END LOOP;
  FOR r IN UPDATE ccm.security_incidents SET report_warned_at = now()
            WHERE authority_notified_at IS NULL AND report_warned_at IS NULL AND risk IN ('unknown','risk','high_risk')
              AND status <> 'closed' AND authority_deadline_at < now() + interval '24 hours'
            RETURNING incident_id LOOP
    n_inc := n_inc + 1;
    PERFORM ccm.ops_event('legal', 'incident_report_due', NULL, 'error');
  END LOOP;
  SELECT greatest(coalesce(default_days, 365), 365) INTO days FROM ccm.retention_catalog WHERE data_kind = 'consent_evidence';
  DELETE FROM ccm.consent_evidence_archive WHERE archived_at < now() - make_interval(days => days);
  GET DIAGNOSTICS n_ce = ROW_COUNT;
  UPDATE ccm.retention_catalog SET last_run_at = now() WHERE data_kind = 'consent_evidence';
  SELECT default_days INTO days FROM ccm.retention_catalog WHERE data_kind = 'dsr_subject';
  UPDATE ccm.dsr_requests SET subject_enc = NULL, updated_at = now()
   WHERE subject_enc IS NOT NULL AND status IN ('completed','rejected') AND completed_at < now() - make_interval(days => coalesce(days, 1095));
  GET DIAGNOSTICS n_ret = ROW_COUNT;
  UPDATE ccm.retention_catalog SET last_run_at = now() WHERE data_kind = 'dsr_subject';
  RETURN jsonb_build_object('in_force', n_force, 'superseded', n_sup, 'dsr_warned', n_warn, 'dsr_overdue', n_over,
                            'incident_warnings', n_inc, 'dsr_subject_deleted', n_ret, 'consent_evidence_deleted', n_ce);
END $f$;

-- =====================================================================================================
-- 14  RLS und Rechte
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['legal_acceptances','legal_contracts','legal_org_terms','dsr_requests','support_access_grants',
                           'consent_text_versions'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
  FOREACH t IN ARRAY ARRAY['legal_contract_fields','consent_evidence_archive','legal_documents','legal_requirements','legal_subprocessors','legal_subprocessor_history',
                           'legal_subprocessor_lists','dsr_deadlines','retention_catalog','security_incidents'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
-- Mandanten lesen nur veröffentlichte (bzw. danach abgelöste/archivierte) Versionen
DROP POLICY IF EXISTS app_published ON ccm.legal_documents;
CREATE POLICY app_published ON ccm.legal_documents FOR SELECT TO ccm_app
  USING (status IN ('published','in_force','superseded','archived') AND published_at IS NOT NULL);
DROP POLICY IF EXISTS app_read ON ccm.legal_requirements;
CREATE POLICY app_read ON ccm.legal_requirements FOR SELECT TO ccm_app USING (true);
DROP POLICY IF EXISTS app_read ON ccm.legal_subprocessor_lists;
CREATE POLICY app_read ON ccm.legal_subprocessor_lists FOR SELECT TO ccm_app USING (true);
DROP POLICY IF EXISTS app_read ON ccm.dsr_deadlines;
CREATE POLICY app_read ON ccm.dsr_deadlines FOR SELECT TO ccm_app USING (true);
DROP POLICY IF EXISTS app_read ON ccm.retention_catalog;
CREATE POLICY app_read ON ccm.retention_catalog FOR SELECT TO ccm_app USING (true);
DROP POLICY IF EXISTS app_published ON ccm.legal_org_terms;
CREATE POLICY app_published ON ccm.legal_org_terms AS RESTRICTIVE FOR SELECT TO ccm_app
  USING (status IN ('published','in_force','superseded','archived'));

GRANT SELECT ON ccm.legal_documents, ccm.legal_requirements, ccm.legal_subprocessor_lists, ccm.dsr_deadlines, ccm.retention_catalog
  TO ccm_app;
GRANT SELECT, INSERT ON ccm.legal_acceptances, ccm.consent_text_versions TO ccm_app;
GRANT SELECT, INSERT ON ccm.legal_contracts TO ccm_app;
GRANT UPDATE (status, signatory_title, signatory_email, customer_signed_by, customer_signed_at, customer_ip, customer_ua_hash, updated_at)
  ON ccm.legal_contracts TO ccm_app;
GRANT SELECT ON ccm.legal_org_terms TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.dsr_requests, ccm.support_access_grants TO ccm_app;

REVOKE ALL ON FUNCTION ccm.legal_semver(text), ccm.legal_transition_ok(text, text), ccm.legal_documents_guard(),
  ccm.legal_frontmatter(text), ccm.legal_doc_import(text, text), ccm.legal_subprocessors_stamp(), ccm.legal_subprocessors_hist(),
  ccm.legal_append_only(), ccm.legal_org_terms_guard(), ccm.legal_contracts_guard(), ccm.legal_status_raw(text),
  ccm.legal_status(text), ccm.legal_ready(text), ccm.legal_assert_ready(text), ccm.orgs_legal_gate(),
  ccm.legal_contract_sources_raw(text, text, text, boolean), ccm.legal_contract_sources(text, text, text),
  ccm.legal_contract_current(uuid), ccm.privacy_restrict(text, uuid, boolean, uuid, inet), ccm.privacy_object(text, uuid, uuid, inet),
  ccm.privacy_erase_extras(text, bytea, text, uuid, inet), ccm.privacy_export_extras(text, uuid), ccm.automation_runs_restricted(),
  ccm.consents_archive(), ccm.privacy_record_consent(text, uuid, text, text, timestamptz, text, text, text, text, uuid, inet),
  ccm.privacy_consent_stats(text), ccm.admin_legal_contract_fields(bytea, text, jsonb, text, inet), ccm.suppressions_restriction_guard(),
  ccm.privacy_ai_blocked(text, text[]), ccm.support_content_access_allowed(text), ccm.legal_incident_notices(text),
  ccm.legal_operator_access(text, bigint, int), ccm.legal_doc_row(ccm.legal_documents, boolean),
  ccm.admin_legal_documents(bytea, text, text, inet), ccm.admin_legal_document(bytea, uuid, inet),
  ccm.admin_legal_import(bytea, text[], text, inet), ccm.admin_legal_document_status(bytea, uuid, text, text, text, inet),
  ccm.legal_contract_row(ccm.legal_contracts, boolean), ccm.admin_legal_contracts(bytea, text, text, inet),
  ccm.admin_legal_contract(bytea, uuid, inet), ccm.admin_legal_contract_sources(bytea, text, text, text, boolean, inet),
  ccm.admin_legal_contract_insert(bytea, text, text, text, jsonb, text, text, text, boolean, text, inet),
  ccm.admin_legal_countersign(bytea, uuid, text, text, text, inet), ccm.admin_legal_terminate(bytea, uuid, text, inet),
  ccm.legal_term_row(ccm.legal_org_terms), ccm.legal_org_view(text), ccm.admin_legal_orgs(bytea, inet),
  ccm.admin_legal_org(bytea, text, inet), ccm.admin_legal_term_create(bytea, text, jsonb, bytea, text, inet),
  ccm.admin_legal_term_status(bytea, uuid, text, text, text, inet), ccm.legal_subprocessor_row(ccm.legal_subprocessors),
  ccm.admin_legal_subprocessors(bytea, inet), ccm.admin_legal_subprocessor_put(bytea, uuid, jsonb, text, inet),
  ccm.admin_legal_subprocessor_publish(bytea, date, text, text, inet), ccm.legal_incident_row(ccm.security_incidents),
  ccm.admin_legal_incidents(bytea, inet), ccm.admin_legal_incident_put(bytea, uuid, jsonb, text, inet),
  ccm.admin_legal_incident_notice(bytea, uuid, text, text, inet), ccm.admin_legal_dsr(bytea, inet),
  ccm.admin_legal_dsr_deadline(bytea, text, int, text, text, inet), ccm.legal_worker_round()
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  ccm.legal_status(text), ccm.legal_ready(text), ccm.legal_contract_sources(text, text, text), ccm.legal_contract_current(uuid),
  ccm.privacy_restrict(text, uuid, boolean, uuid, inet), ccm.privacy_object(text, uuid, uuid, inet),
  ccm.privacy_erase_extras(text, bytea, text, uuid, inet), ccm.privacy_export_extras(text, uuid), ccm.privacy_ai_blocked(text, text[]),
  ccm.privacy_record_consent(text, uuid, text, text, timestamptz, text, text, text, text, uuid, inet), ccm.privacy_consent_stats(text),
  ccm.admin_legal_contract_fields(bytea, text, jsonb, text, inet),
  ccm.support_content_access_allowed(text), ccm.legal_incident_notices(text), ccm.legal_operator_access(text, bigint, int),
  ccm.admin_legal_documents(bytea, text, text, inet), ccm.admin_legal_document(bytea, uuid, inet),
  ccm.admin_legal_import(bytea, text[], text, inet), ccm.admin_legal_document_status(bytea, uuid, text, text, text, inet),
  ccm.admin_legal_contracts(bytea, text, text, inet), ccm.admin_legal_contract(bytea, uuid, inet),
  ccm.admin_legal_contract_sources(bytea, text, text, text, boolean, inet),
  ccm.admin_legal_contract_insert(bytea, text, text, text, jsonb, text, text, text, boolean, text, inet),
  ccm.admin_legal_countersign(bytea, uuid, text, text, text, inet), ccm.admin_legal_terminate(bytea, uuid, text, inet),
  ccm.admin_legal_orgs(bytea, inet), ccm.admin_legal_org(bytea, text, inet),
  ccm.admin_legal_term_create(bytea, text, jsonb, bytea, text, inet), ccm.admin_legal_term_status(bytea, uuid, text, text, text, inet),
  ccm.admin_legal_subprocessors(bytea, inet), ccm.admin_legal_subprocessor_put(bytea, uuid, jsonb, text, inet),
  ccm.admin_legal_subprocessor_publish(bytea, date, text, text, inet), ccm.admin_legal_incidents(bytea, inet),
  ccm.admin_legal_incident_put(bytea, uuid, jsonb, text, inet), ccm.admin_legal_incident_notice(bytea, uuid, text, text, inet),
  ccm.admin_legal_dsr(bytea, inet), ccm.admin_legal_dsr_deadline(bytea, text, int, text, text, inet)
TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.legal_worker_round() TO ccm_worker;
RESET ROLE;
