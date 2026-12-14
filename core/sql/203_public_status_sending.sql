-- Öffentliche Statusseite: "sending" ist nur dann ein angebotener Bereich, wenn mindestens eine verifizierte
-- Standard-Absenderdomain existiert (sonst not_available statt operational). Korrektur zu 201 (dort nicht geändert).
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.ops_public_status_v2(_mail_configured boolean, _webmail_configured boolean) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE out jsonb := ccm.ops_public_status(_mail_configured, _webmail_configured);
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities WHERE is_default AND domain_status = 'verified') THEN
    out := jsonb_set(out, '{components,sending}', '"not_available"');
  END IF;
  RETURN out;
END $f$;
REVOKE ALL ON FUNCTION ccm.ops_public_status_v2(boolean, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.ops_public_status_v2(boolean, boolean) TO ccm_app, ccm_worker;

RESET ROLE;
