-- Korrekturen nach Codeprüfung: Zustellereignisse und Protokoll nur über Funktionen je Mandant; Protokoll aus der API nur für den
-- Mandanten der Transaktion.
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.message_events(_org text, _ids text[])
RETURNS TABLE(provider_email_id text, type text, occurred_at timestamptz, recipients text[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT e.provider_email_id, e.type, e.occurred_at, e.recipients FROM ccm.delivery_events e
   WHERE ccm.org_guard(_org) AND e.provider_email_id = ANY(_ids)
     AND EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.org_id = _org AND j.provider_email_id = e.provider_email_id)
   ORDER BY e.occurred_at $f$;

CREATE OR REPLACE FUNCTION ccm.org_audit(_org text, _before bigint, _limit int)
RETURNS TABLE(id bigint, at timestamptz, actor text, action text, target_type text, target_id text, details jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT a.id, a.at, coalesce(u.display_name, a.actor_label), a.action, a.target_type, a.target_id, a.details
    FROM ccm.audit a LEFT JOIN ccm.users u ON u.user_id = a.user_id
   WHERE ccm.org_guard(_org) AND a.org_id = _org AND (_before IS NULL OR a.id < _before)
   ORDER BY a.id DESC LIMIT least(greatest(_limit, 1), 100) $f$;

-- API schreibt Protokoll nur für den eigenen Mandanten
CREATE OR REPLACE FUNCTION ccm.app_log(_user uuid, _action text, _ttype text, _tid text, _details jsonb, _ip inet)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o text := nullif(current_setting('ccm.org_id', true), '');
BEGIN
  IF o IS NULL THEN PERFORM ccm.fail('forbidden'); END IF;
  PERFORM ccm.log(o, _user, NULL, _action, _ttype, _tid, _details, _ip);
END $f$;

REVOKE ALL ON FUNCTION ccm.message_events(text, text[]), ccm.org_audit(text, bigint, int),
  ccm.app_log(uuid, text, text, text, jsonb, inet) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.message_events(text, text[]), ccm.org_audit(text, bigint, int),
  ccm.app_log(uuid, text, text, text, jsonb, inet) TO ccm_app;
REVOKE EXECUTE ON FUNCTION ccm.log(text, uuid, text, text, text, text, jsonb, inet) FROM ccm_app;
RESET ROLE;
