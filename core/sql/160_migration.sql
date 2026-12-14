-- RyhCC Mail – Strang Migrationscenter (Umzug von Zoho Mail, Google Workspace, Microsoft 365 oder beliebigem IMAP-Server)
-- Siehe docs/MIGRATION.md. Vertrag: api/fragments/migration.yaml.
--
-- Regeln dieser Migration:
--   * Projekte (Quelle: Typ, Host, Port, TLS) und Postfach-Jobs (Quellkonto → Ziel-Postfach aus ccm.mailboxes, Strang 110).
--   * Zugangsdaten der Quelle: AES-256-GCM (ccm.security.seal, eigener Schlüssel CCM_MIGRATION_KEY, AAD = Job), nur schreibbar:
--     ccm_app darf die Spalte cred_enc setzen, aber NICHT lesen (Spaltenrechte). Nur der Worker entschlüsselt.
--     Gelöscht nach Abschluss/Abbruch sofort, sonst spätestens 7 Tage nach dem Setzen (ccm.migration_housekeeping).
--   * Fortschritt und Wiederaufnahme je Ordner (UIDVALIDITY + letzte UID), Dubletten nur als HMAC-Hash je Job.
--   * Berichte enthalten keine Inhalte (kein Betreff, keine Absender/Empfänger) – nur Ordnernamen, UID, Größe, Grundcode.
--   * Recht migration.manage (owner, admin); Tariffunktion 'migration' (Pilot: an).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte und Tariffunktion
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission) VALUES ('owner', 'migration.manage'), ('admin', 'migration.manage')
ON CONFLICT DO NOTHING;

-- Pilot-Tarif: Migration an (ergänzt nur, überschreibt keine Betreiberentscheidung)
UPDATE ccm.plans SET features = '{"migration": true}'::jsonb || features WHERE plan_id = 'pilot';

-- Falls der Betreiber-Strang (090) fehlt: ccm.org_feature als Platzhalter (immer true), sonst unverändert
DO $$
BEGIN
  IF to_regprocedure('ccm.org_feature(text,text)') IS NULL THEN
    EXECUTE $e$CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean LANGUAGE sql STABLE
               SECURITY DEFINER SET search_path = '' AS 'SELECT true'$e$;
    EXECUTE 'REVOKE ALL ON FUNCTION ccm.org_feature(text, text) FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION ccm.org_feature(text, text) TO ccm_app, ccm_worker';
  END IF;
END $$;

-- =====================================================================================================
-- Kontakte: Position, Abteilung, Telefon (für den Kontakte-Umzug aus Google/Outlook/Zoho/vCard; alle optional).
-- ccm_app/ccm_worker haben Tabellenrechte auf ccm.contacts (001) – die neuen Spalten sind damit les-/schreibbar.
-- Anzeige/Bearbeitung über /api/contacts: Patch docs/patches/migration-contact-fields.patch (app.py, csvimport.py).
-- =====================================================================================================
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS position text;
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS department text;
ALTER TABLE ccm.contacts ADD COLUMN IF NOT EXISTS phone text;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'contacts_position_len' AND conrelid = 'ccm.contacts'::regclass) THEN
    ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_position_len
      CHECK (position IS NULL OR (length(position) BETWEEN 1 AND 120 AND position !~ '[\x00-\x1f\x7f]'));
    ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_department_len
      CHECK (department IS NULL OR (length(department) BETWEEN 1 AND 120 AND department !~ '[\x00-\x1f\x7f]'));
    ALTER TABLE ccm.contacts ADD CONSTRAINT contacts_phone_fmt
      CHECK (phone IS NULL OR (length(phone) BETWEEN 1 AND 40 AND phone ~ '^[0-9+()./ -]+$'));
  END IF;
END $$;

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
-- Projekt = eine Quelle (Anbieter + Server) einer Organisation; Optionen gelten für alle Jobs des Projekts.
CREATE TABLE IF NOT EXISTS ccm.migration_projects (
  project_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120 AND name !~ '[\x00-\x1f<>"]'),
  source_type text NOT NULL CHECK (source_type IN ('imap_generic','zoho','google','microsoft')),
  host text NOT NULL CHECK (host = lower(host) AND length(host) BETWEEN 3 AND 253
                            AND host ~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$'),
  port int NOT NULL CHECK (port IN (993, 143)),
  security text NOT NULL CHECK (security IN ('ssl','starttls')),
  auth_method text NOT NULL DEFAULT 'password' CHECK (auth_method IN ('password','oauth2')),
  options jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(options) = 'object'),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((port = 993) = (security = 'ssl')));
CREATE INDEX IF NOT EXISTS migration_projects_org ON ccm.migration_projects(org_id, created_at DESC);

-- Job = ein Quellkonto → ein Ziel-Postfach
CREATE TABLE IF NOT EXISTS ccm.migration_jobs (
  job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  project_id uuid NOT NULL REFERENCES ccm.migration_projects(project_id) ON DELETE CASCADE,
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,  -- nie abgeglichene Postfächer werden gelöscht
  source_username text NOT NULL CHECK (length(source_username) BETWEEN 1 AND 254 AND source_username !~ '[\x00-\x20<>"]'),
  -- Zugangsdaten (nur Worker liest): seal(json{"u","p"}, aad = 'ccm-migration:' || job_id)
  cred_enc bytea CHECK (octet_length(cred_enc) <= 4096),
  has_credentials boolean GENERATED ALWAYS AS (cred_enc IS NOT NULL) STORED,
  cred_set_at timestamptz,
  cred_expires_at timestamptz,
  cred_wiped_at timestamptz,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','queued','running','paused','target_pending_infrastructure',
                                                         'cancelling','cancelled','completed','completed_with_errors','failed')),
  preflight_state text NOT NULL DEFAULT 'none' CHECK (preflight_state IN ('none','requested','running','ok','failed')),
  preflight jsonb,
  preflight_at timestamptz,
  preflight_error text CHECK (length(preflight_error) <= 80),
  preflight_lease_until timestamptz,
  last_error text CHECK (length(last_error) <= 80),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz,
  wait_reason text CHECK (length(wait_reason) <= 80),
  folders_total int NOT NULL DEFAULT 0,
  folders_done int NOT NULL DEFAULT 0,
  messages_total bigint NOT NULL DEFAULT 0,
  messages_done bigint NOT NULL DEFAULT 0,
  messages_skipped bigint NOT NULL DEFAULT 0,
  messages_duplicate bigint NOT NULL DEFAULT 0,
  messages_failed bigint NOT NULL DEFAULT 0,
  bytes_total bigint NOT NULL DEFAULT 0,
  bytes_done bigint NOT NULL DEFAULT 0,
  active_seconds double precision NOT NULL DEFAULT 0,
  window_start timestamptz,                         -- Tageslimit des Anbieters (z. B. Gmail-IMAP-Download)
  window_bytes bigint NOT NULL DEFAULT 0,
  dedupe_salt bytea NOT NULL DEFAULT public.gen_random_bytes(32),
  started_at timestamptz,
  finished_at timestamptz,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS migration_jobs_project ON ccm.migration_jobs(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS migration_jobs_due ON ccm.migration_jobs(next_attempt_at)
  WHERE status IN ('queued','running','target_pending_infrastructure','cancelling');
CREATE INDEX IF NOT EXISTS migration_jobs_preflight ON ccm.migration_jobs(preflight_state) WHERE preflight_state IN ('requested','running');
CREATE INDEX IF NOT EXISTS migration_jobs_creds ON ccm.migration_jobs(cred_expires_at) WHERE cred_enc IS NOT NULL;
-- Ein Ziel-Postfach hat höchstens einen laufenden Job (keine gleichzeitigen Schreiber)
CREATE UNIQUE INDEX IF NOT EXISTS migration_jobs_one_active ON ccm.migration_jobs(mailbox_id)
  WHERE status IN ('queued','running','paused','target_pending_infrastructure','cancelling');

-- Ordnerplan und Wiederaufnahmepunkt je Job
CREATE TABLE IF NOT EXISTS ccm.migration_folders (
  folder_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL REFERENCES ccm.migration_jobs(job_id) ON DELETE CASCADE,
  source_name text NOT NULL CHECK (length(source_name) BETWEEN 1 AND 1000),
  delimiter text CHECK (length(delimiter) <= 1),
  special_use text NOT NULL DEFAULT 'none'
    CHECK (special_use IN ('inbox','sent','drafts','trash','junk','archive','all','flagged','important','none')),
  target_name text NOT NULL CHECK (length(target_name) BETWEEN 1 AND 1000 AND target_name !~ '[\x00-\x1f*%]'),
  selected boolean NOT NULL DEFAULT true,
  user_set boolean NOT NULL DEFAULT false,          -- Auswahl/Ziel vom Benutzer geändert (Vorabprüfung überschreibt nicht)
  exclude_reason text CHECK (length(exclude_reason) <= 40),
  dedupe_scope text NOT NULL DEFAULT 'folder' CHECK (dedupe_scope IN ('folder','global')),  -- global: Gmail „Alle Nachrichten“
  position int NOT NULL DEFAULT 0,
  messages_total bigint NOT NULL DEFAULT 0,
  bytes_total bigint NOT NULL DEFAULT 0,
  uidvalidity bigint,
  last_uid bigint NOT NULL DEFAULT 0,
  inflight_uid bigint,                              -- APPEND begonnen, Ergebnis noch nicht festgeschrieben
  uidvalidity_resets int NOT NULL DEFAULT 0,
  messages_done bigint NOT NULL DEFAULT 0,
  messages_skipped bigint NOT NULL DEFAULT 0,
  messages_duplicate bigint NOT NULL DEFAULT 0,
  messages_failed bigint NOT NULL DEFAULT 0,
  bytes_done bigint NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done','error','excluded')),
  last_error text CHECK (length(last_error) <= 80),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (job_id, source_name));

-- Dubletten: nur HMAC-SHA256(dedupe_salt, Ziel/Schlüssel) – keine Message-ID, kein Inhalt
CREATE TABLE IF NOT EXISTS ccm.migration_dedupe (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL REFERENCES ccm.migration_jobs(job_id) ON DELETE CASCADE,
  hash bytea NOT NULL CHECK (octet_length(hash) = 32),
  PRIMARY KEY (job_id, hash));

-- Übersprungene/fehlgeschlagene Nachrichten für den Bericht (ohne Inhalt: Ordner, UID, Größe, Grundcode)
CREATE TABLE IF NOT EXISTS ccm.migration_issues (
  issue_id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL REFERENCES ccm.migration_jobs(job_id) ON DELETE CASCADE,
  folder_id uuid REFERENCES ccm.migration_folders(folder_id) ON DELETE CASCADE,
  uid bigint,
  size bigint,
  kind text NOT NULL CHECK (kind IN ('skipped','failed')),
  reason text NOT NULL CHECK (reason ~ '^[a-z0-9_]{1,40}$'),
  at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS migration_issues_job ON ccm.migration_issues(job_id, issue_id);

-- =====================================================================================================
-- Row-Level-Security
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['migration_projects','migration_jobs','migration_folders','migration_dedupe','migration_issues'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- Ziel-Postfach muss zur Organisation gehören (Mandantentrennung auch bei fremden IDs)
CREATE OR REPLACE FUNCTION ccm.migration_job_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.mailboxes m WHERE m.mailbox_id = NEW.mailbox_id AND m.org_id = NEW.org_id)
     OR NOT EXISTS (SELECT 1 FROM ccm.migration_projects p WHERE p.project_id = NEW.project_id AND p.org_id = NEW.org_id) THEN
    PERFORM ccm.fail('not_found');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS migration_job_guard ON ccm.migration_jobs;
CREATE TRIGGER migration_job_guard BEFORE INSERT OR UPDATE OF mailbox_id, project_id, org_id ON ccm.migration_jobs
  FOR EACH ROW EXECUTE FUNCTION ccm.migration_job_guard();

-- =====================================================================================================
-- Worker (alle Mandanten, SECURITY DEFINER)
-- =====================================================================================================
-- Nächsten fälligen Job vergeben. _kind 'preflight' | 'copy'. Höchstens _max_per_org gleichzeitig laufende Kopierjobs je
-- Organisation (Verbindungen zur Quelle begrenzen). -> (job_id, org_id) oder nichts.
CREATE OR REPLACE FUNCTION ccm.migration_claim(_kind text, _lease interval, _max_per_org int)
RETURNS TABLE(job_id uuid, org_id text) LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
#variable_conflict use_column
DECLARE r record;
BEGIN
  IF _kind = 'preflight' THEN
    FOR r IN
      SELECT j.job_id, j.org_id FROM ccm.migration_jobs j JOIN ccm.orgs o ON o.org_id = j.org_id
       WHERE (j.preflight_state = 'requested' OR (j.preflight_state = 'running' AND j.preflight_lease_until < now()))
         AND o.status IN ('active','onboarding')
       ORDER BY j.updated_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED
    LOOP
      UPDATE ccm.migration_jobs SET preflight_state = 'running', preflight_lease_until = now() + _lease
       WHERE migration_jobs.job_id = r.job_id;
      job_id := r.job_id; org_id := r.org_id;
      RETURN NEXT;
    END LOOP;
    RETURN;
  END IF;
  IF _kind <> 'copy' THEN PERFORM ccm.fail('invalid'); END IF;
  FOR r IN
    SELECT j.job_id, j.org_id FROM ccm.migration_jobs j JOIN ccm.orgs o ON o.org_id = j.org_id
     WHERE j.status IN ('queued','running','target_pending_infrastructure','cancelling')
       AND j.next_attempt_at <= now() AND (j.lease_until IS NULL OR j.lease_until < now())
       AND (j.status = 'cancelling' OR (o.status IN ('active','onboarding') AND ccm.org_feature(j.org_id, 'migration')))
       AND (j.status = 'cancelling' OR (SELECT count(*) FROM ccm.migration_jobs x
                                         WHERE x.org_id = j.org_id AND x.job_id <> j.job_id AND x.status = 'running'
                                           AND x.lease_until > now()) < greatest(coalesce(_max_per_org, 2), 1))
     ORDER BY j.next_attempt_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED
  LOOP
    UPDATE ccm.migration_jobs SET lease_until = now() + _lease WHERE migration_jobs.job_id = r.job_id;
    job_id := r.job_id; org_id := r.org_id;
    RETURN NEXT;
  END LOOP;
END $f$;

-- Zugangsdaten löschen: abgeschlossene/abgebrochene Jobs sofort, alle anderen 7 Tage nach dem Setzen.
-- Dubletten-Hashes 30 Tage nach Abschluss entfernen. -> Zahl geänderter Jobs
CREATE OR REPLACE FUNCTION ccm.migration_housekeeping() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k int := 0; g record;
BEGIN
  FOR g IN
    UPDATE ccm.migration_jobs SET cred_enc = NULL, cred_wiped_at = now(), updated_at = now()
     WHERE cred_enc IS NOT NULL
       AND (status IN ('completed','completed_with_errors','cancelled') OR cred_expires_at <= now())
    RETURNING org_id, job_id, status
  LOOP
    PERFORM ccm.log(g.org_id, NULL, 'system', 'migration.job.credentials_wiped', 'migration_job', g.job_id::text,
                    jsonb_build_object('reason', CASE WHEN g.status IN ('completed','completed_with_errors','cancelled')
                                                      THEN 'finished' ELSE 'expired' END), NULL);
    k := k + 1;
  END LOOP;
  -- laufende Jobs ohne Zugangsdaten anhalten (Benutzer muss neu eingeben)
  UPDATE ccm.migration_jobs SET status = 'paused', last_error = 'credentials_required', lease_until = NULL, updated_at = now()
   WHERE cred_enc IS NULL AND status IN ('queued','running','target_pending_infrastructure')
     AND (lease_until IS NULL OR lease_until < now());
  DELETE FROM ccm.migration_dedupe d USING ccm.migration_jobs j
   WHERE d.job_id = j.job_id AND j.finished_at < now() - interval '30 days';
  -- abgelaufene Vorabprüfungen freigeben
  UPDATE ccm.migration_jobs SET preflight_state = 'failed', preflight_error = 'timeout'
   WHERE preflight_state = 'running' AND preflight_lease_until < now() - interval '30 minutes';
  RETURN k;
END $f$;

-- Abschluss protokollieren (nur Zahlen)
CREATE OR REPLACE FUNCTION ccm.migration_log(_org text, _job uuid, _action text, _details jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF _action NOT IN ('migration.job.completed','migration.job.cancelled','migration.job.failed','migration.job.paused',
                     'migration.preflight.done') THEN
    PERFORM ccm.fail('invalid');
  END IF;
  PERFORM ccm.log(_org, NULL, 'system', _action, 'migration_job', _job::text, coalesce(_details, '{}'::jsonb), NULL);
END $f$;

-- =====================================================================================================
-- Rechte auf Tabellen und Funktionen
-- =====================================================================================================
GRANT SELECT, INSERT, DELETE ON ccm.migration_projects TO ccm_app;
GRANT UPDATE (name, options, status, updated_at) ON ccm.migration_projects TO ccm_app;
GRANT SELECT ON ccm.migration_projects TO ccm_worker;

-- API: alle Spalten außer cred_enc lesbar; cred_enc nur schreibbar (write-only)
GRANT SELECT (job_id, org_id, project_id, mailbox_id, source_username, has_credentials, cred_set_at, cred_expires_at,
              cred_wiped_at, status, preflight_state, preflight, preflight_at, preflight_error, last_error, attempts,
              next_attempt_at, lease_until, wait_reason, folders_total, folders_done, messages_total, messages_done,
              messages_skipped, messages_duplicate, messages_failed, bytes_total, bytes_done, active_seconds, window_start,
              window_bytes, started_at, finished_at, created_by, created_at, updated_at)
  ON ccm.migration_jobs TO ccm_app;
GRANT INSERT (org_id, project_id, mailbox_id, source_username, created_by) ON ccm.migration_jobs TO ccm_app;
GRANT UPDATE (cred_enc, cred_set_at, cred_expires_at, cred_wiped_at, status, preflight_state, preflight_error, last_error,
              attempts, next_attempt_at, wait_reason, folders_total, messages_total, bytes_total, finished_at, lease_until,
              updated_at)
  ON ccm.migration_jobs TO ccm_app;
GRANT DELETE ON ccm.migration_jobs TO ccm_app;
GRANT SELECT ON ccm.migration_jobs TO ccm_worker;                 -- inkl. cred_enc: nur der Worker entschlüsselt
GRANT UPDATE ON ccm.migration_jobs TO ccm_worker;

GRANT SELECT, DELETE ON ccm.migration_folders TO ccm_app;
GRANT UPDATE (selected, target_name, user_set, updated_at) ON ccm.migration_folders TO ccm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.migration_folders TO ccm_worker;
GRANT SELECT, INSERT ON ccm.migration_dedupe TO ccm_worker;
GRANT SELECT ON ccm.migration_issues TO ccm_app;
GRANT SELECT, INSERT ON ccm.migration_issues TO ccm_worker;
GRANT USAGE ON SEQUENCE ccm.migration_issues_issue_id_seq TO ccm_worker;
GRANT SELECT (mailbox_id, org_id, address, status, quota_bytes, used_bytes, sync_state) ON ccm.mailboxes TO ccm_worker;

REVOKE ALL ON FUNCTION ccm.migration_job_guard(), ccm.migration_claim(text, interval, int), ccm.migration_housekeeping(),
  ccm.migration_log(text, uuid, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.migration_claim(text, interval, int), ccm.migration_housekeeping(),
  ccm.migration_log(text, uuid, text, jsonb) TO ccm_worker;
RESET ROLE;
