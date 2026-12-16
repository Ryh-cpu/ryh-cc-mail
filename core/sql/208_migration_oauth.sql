SET ROLE ccm_owner;
-- 208: OAuth2-Anmeldung bei der Umzugsquelle (Google/Microsoft), ab 2.13.0.
-- Ein Zustand (state) je Anmeldeversuch: nur Hash gespeichert, 10 Minuten gültig, einmal verwendbar. Die Rückkehr von Google/
-- Microsoft trägt keine Sitzung (SameSite=Strict); der state bindet sie an Organisation, Auftrag und anfragende Person.
CREATE TABLE IF NOT EXISTS ccm.migration_oauth_states (
  state_hash bytea PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  job_id uuid NOT NULL REFERENCES ccm.migration_jobs(job_id) ON DELETE CASCADE,
  user_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '10 minutes');
ALTER TABLE ccm.migration_oauth_states ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.migration_oauth_states FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.migration_oauth_states;
CREATE POLICY system ON ccm.migration_oauth_states TO ccm_owner USING (true) WITH CHECK (true);
REVOKE ALL ON ccm.migration_oauth_states FROM PUBLIC, ccm_app, ccm_worker;

CREATE OR REPLACE FUNCTION ccm.migration_oauth_begin(_hash bytea, _org text, _job uuid, _user uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.migration_oauth_states WHERE expires_at < now() OR job_id = _job;
  INSERT INTO ccm.migration_oauth_states(state_hash, org_id, job_id, user_id) VALUES (_hash, _org, _job, _user) $f$;

CREATE OR REPLACE FUNCTION ccm.migration_oauth_consume(_hash bytea)
RETURNS TABLE(org_id text, job_id uuid, user_id uuid) LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.migration_oauth_states s WHERE s.state_hash = _hash AND s.expires_at > now()
  RETURNING s.org_id, s.job_id, s.user_id $f$;

REVOKE ALL ON FUNCTION ccm.migration_oauth_begin(bytea, text, uuid, uuid), ccm.migration_oauth_consume(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.migration_oauth_begin(bytea, text, uuid, uuid), ccm.migration_oauth_consume(bytea) TO ccm_app;
RESET ROLE;
