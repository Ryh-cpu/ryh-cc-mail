-- Öffentliche Archivübersicht /archive/{org}: bei abgeschalteter Tarif-Funktion `archive` 404 wie die Einzelseite
-- (Vertrag x-plan-gate not_found; gefunden durch test_plan_gates). Eng begrenzte Abfrage nur für diesen Zweck –
-- die App-Rolle bekommt keinen allgemeinen Zugriff auf Tarif-Schalter fremder Organisationen.
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.archive_public_enabled(_org text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = _org AND o.status <> 'ended') AND ccm.cplus_feature(_org, 'archive') $f$;

REVOKE ALL ON FUNCTION ccm.archive_public_enabled(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.archive_public_enabled(text) TO ccm_app;

RESET ROLE;
