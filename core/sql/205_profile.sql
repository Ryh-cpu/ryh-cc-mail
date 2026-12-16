-- 205: Eigener Name (Einrichtung beim ersten Anmelden) und persönlicher Fortschritt (Name, Signatur).
-- Der Name wird zusätzlich in der Anmeldung (Zitadel) gesetzt, weil die Anmeldung ihn bei jedem Login liefert (ccm.login_finish).
ALTER TABLE ccm.users ADD COLUMN IF NOT EXISTS profile_confirmed_at timestamptz;

CREATE OR REPLACE FUNCTION ccm.set_my_name(_user uuid, _name text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.users SET display_name = btrim(_name), profile_confirmed_at = now()
   WHERE user_id = _user AND length(btrim(_name)) BETWEEN 1 AND 120 AND _name !~ '[[:cntrl:]]' $f$;

CREATE OR REPLACE FUNCTION ccm.my_identity(_user uuid) RETURNS TABLE(issuer text, subject text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = _user $f$;

CREATE OR REPLACE FUNCTION ccm.my_profile_state(_user uuid, _org text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'name', (SELECT profile_confirmed_at IS NOT NULL FROM ccm.users WHERE user_id = _user),
    'signature', EXISTS (SELECT 1 FROM ccm.signatures s WHERE s.org_id = _org AND s.user_id = _user)) $f$;

REVOKE ALL ON FUNCTION ccm.set_my_name(uuid, text), ccm.my_identity(uuid), ccm.my_profile_state(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.set_my_name(uuid, text), ccm.my_identity(uuid), ccm.my_profile_state(uuid, text) TO ccm_app;
