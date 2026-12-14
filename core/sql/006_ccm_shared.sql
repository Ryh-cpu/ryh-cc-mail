-- Gemeinsame Grundlage für die Ausbaustränge: Kontaktgruppen (API: Strang Kontakte; Zielgruppe: Strang Kampagnen).
SET search_path = '';
SET ROLE ccm_owner;

CREATE TABLE IF NOT EXISTS ccm.contact_groups (
  group_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
  description text CHECK (length(description) <= 300),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, name));

CREATE TABLE IF NOT EXISTS ccm.contact_group_members (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  group_id uuid NOT NULL REFERENCES ccm.contact_groups(group_id) ON DELETE CASCADE,
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (group_id, contact_id));
CREATE INDEX IF NOT EXISTS cgm_contact ON ccm.contact_group_members(contact_id);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['contact_groups','contact_group_members'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.contact_groups, ccm.contact_group_members TO ccm_app;
GRANT SELECT ON ccm.contact_groups, ccm.contact_group_members TO ccm_worker;
RESET ROLE;
