-- Hilfsfunktionen für den Worker: mandantenübergreifend nur IDs liefern; Inhalte liest der Worker danach im Mandantenkontext (RLS).
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.pending_attachments(_limit int)
RETURNS TABLE(attachment_id uuid, org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT attachment_id, org_id FROM ccm.attachments WHERE scan_status = 'pending' ORDER BY created_at LIMIT _limit $f$;

CREATE OR REPLACE FUNCTION ccm.active_orgs()
RETURNS TABLE(org_id text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT org_id FROM ccm.orgs WHERE status IN ('onboarding','active') $f$;

-- Rohdaten abgelaufener oder verworfener Importe entfernen
CREATE OR REPLACE FUNCTION ccm.cleanup() RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.imports SET data = NULL, status = CASE WHEN status = 'uploaded' THEN 'discarded' ELSE status END
   WHERE data IS NOT NULL AND expires_at < now();
  DELETE FROM ccm.login_flows WHERE expires_at < now();
  DELETE FROM ccm.sessions WHERE expires_at < now() OR last_seen < now() - interval '2 hours';
  -- nicht verwendete Entwurfsanhänge nach 7 Tagen
  DELETE FROM ccm.attachments a WHERE a.direction = 'out' AND a.created_at < now() - interval '7 days'
     AND NOT EXISTS (SELECT 1 FROM ccm.message_attachments ma WHERE ma.attachment_id = a.attachment_id) $f$;

REVOKE ALL ON FUNCTION ccm.pending_attachments(int), ccm.active_orgs(), ccm.cleanup() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.pending_attachments(int), ccm.active_orgs(), ccm.cleanup() TO ccm_worker;
RESET ROLE;
