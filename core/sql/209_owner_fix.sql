-- 209: Funktionen aus 205 liefen ohne SET ROLE und gehören dem Superuser. SECURITY DEFINER soll mit ccm_owner laufen
-- (Konvention, geringste Rechte). 205 selbst bleibt unverändert (bereits ausgerollt).
ALTER FUNCTION ccm.set_my_name(uuid, text) OWNER TO ccm_owner;
ALTER FUNCTION ccm.my_identity(uuid) OWNER TO ccm_owner;
ALTER FUNCTION ccm.my_profile_state(uuid, text) OWNER TO ccm_owner;
