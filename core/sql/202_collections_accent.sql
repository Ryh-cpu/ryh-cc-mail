-- Serverbestätigte Vorlagenkollektionen je Organisation (z. B. 'sheslays-collection') und dritte Markenfarbe accent_color.
-- Zuweisung nur durch operator_admin mit Pflichtgrund (protokolliert). Die Oberfläche zeigt eine Kollektion nur, wenn
-- GET /api/me sie in collection_grants für die aktive Organisation liefert. Keine automatische Zuweisung.
SET search_path = '';
SET ROLE ccm_owner;

ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS accent_color text CHECK (accent_color ~ '^#[0-9a-fA-F]{6}$');
GRANT UPDATE (accent_color) ON ccm.orgs TO ccm_app;

CREATE TABLE IF NOT EXISTS ccm.org_collection_grants (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  collection_key text NOT NULL CHECK (collection_key ~ '^[a-z][a-z0-9-]{1,59}$'),
  can_use boolean NOT NULL,
  granted_by text NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 5 AND 500),
  granted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, collection_key));
ALTER TABLE ccm.org_collection_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.org_collection_grants FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.org_collection_grants;
CREATE POLICY system ON ccm.org_collection_grants TO ccm_owner USING (true) WITH CHECK (true);
REVOKE ALL ON ccm.org_collection_grants FROM PUBLIC, ccm_app, ccm_worker;

-- Mandantensicht: nur die eigene, aktive Organisation (org_guard), nur nutzbare Freigaben
CREATE OR REPLACE FUNCTION ccm.my_collection_grants(_org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce(jsonb_agg(jsonb_build_object('collection_key', g.collection_key, 'org_id', g.org_id, 'can_use', g.can_use,
                                               'server_confirmed', true) ORDER BY g.collection_key), '[]'::jsonb)
  FROM ccm.org_collection_grants g
  WHERE ccm.org_guard(_org) AND g.org_id = _org AND g.can_use $f$;
REVOKE ALL ON FUNCTION ccm.my_collection_grants(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.my_collection_grants(text) TO ccm_app;

-- Betreiber: lesen (alle Betreiberrollen)
CREATE OR REPLACE FUNCTION ccm.admin_collection_grants(_tok bytea, _org text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false);
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  RETURN jsonb_build_object('org_id', _org, 'items', coalesce((
    SELECT jsonb_agg(jsonb_build_object('collection_key', collection_key, 'can_use', can_use, 'granted_by', granted_by,
                                        'reason', reason, 'granted_at', granted_at) ORDER BY collection_key)
    FROM ccm.org_collection_grants WHERE org_id = _org), '[]'::jsonb));
END $f$;

-- Betreiber: setzen (true/false) oder entfernen (null); nur operator_admin, Pflichtgrund, Protokoll
CREATE OR REPLACE FUNCTION ccm.admin_collection_grant(_tok bytea, _org text, _key text, _p jsonb, _reason text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); rsn text := ccm.op_text(_reason, 5, 500, 'reason'); o ccm.orgs;
        prev boolean;
BEGIN
  IF _key IS NULL OR _key !~ '^[a-z][a-z0-9-]{1,59}$' THEN PERFORM ccm.fail('invalid', '{"fields": {"collection_key": "invalid"}}'); END IF;
  IF coalesce(jsonb_typeof(_p), '') <> 'object' OR NOT (_p ? 'can_use') OR jsonb_typeof(_p->'can_use') NOT IN ('boolean','null') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"can_use": "invalid"}}');
  END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF o.status = 'ended' THEN PERFORM ccm.fail('org_ended'); END IF;
  SELECT can_use INTO prev FROM ccm.org_collection_grants WHERE org_id = _org AND collection_key = _key;
  IF jsonb_typeof(_p->'can_use') = 'boolean' THEN
    INSERT INTO ccm.org_collection_grants(org_id, collection_key, can_use, granted_by, reason)
    VALUES (_org, _key, (_p->>'can_use')::boolean, 'operator:' || op.display_name, rsn)
    ON CONFLICT (org_id, collection_key) DO UPDATE SET can_use = excluded.can_use, granted_by = excluded.granted_by,
                                                       reason = excluded.reason, granted_at = now();
  ELSE
    DELETE FROM ccm.org_collection_grants WHERE org_id = _org AND collection_key = _key;
  END IF;
  PERFORM ccm.op_log(op, 'org.collection', _org, 'collection', _key,
                     jsonb_build_object('reason', rsn, 'previous', prev, 'can_use', _p->'can_use'),
                     jsonb_build_object('collection_key', _key, 'can_use', _p->'can_use'), _ip);
  RETURN ccm.admin_collection_grants(_tok, _org);
END $f$;
REVOKE ALL ON FUNCTION ccm.admin_collection_grants(bytea, text), ccm.admin_collection_grant(bytea, text, text, jsonb, text, inet) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.admin_collection_grants(bytea, text), ccm.admin_collection_grant(bytea, text, text, jsonb, text, inet) TO ccm_app;

-- Pilotorganisation SheSlays: exklusive Kollektion zuweisen (Auftrag Lars, Dezember 2026), nur falls vorhanden und nicht
-- beendet; protokolliert. Ändert weder Versandmodus noch Tarif, Limits oder Funktionen.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = 'sheslays' AND status <> 'ended')
     AND NOT EXISTS (SELECT 1 FROM ccm.org_collection_grants WHERE org_id = 'sheslays' AND collection_key = 'sheslays-collection') THEN
    INSERT INTO ccm.org_collection_grants(org_id, collection_key, can_use, granted_by, reason)
    VALUES ('sheslays', 'sheslays-collection', true, 'migration:202', 'Pilotorganisation SheSlays – exklusive Vorlagenkollektion (Auftrag Lars)');
    PERFORM ccm.log('sheslays', NULL, 'migration:202', 'org.collection', 'collection', 'sheslays-collection',
                    '{"can_use": true, "source": "migration"}'::jsonb, NULL);
  END IF;
END $$;

RESET ROLE;
