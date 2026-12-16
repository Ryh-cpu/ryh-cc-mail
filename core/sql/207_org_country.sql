SET ROLE ccm_owner;
-- 207: Sitzland in den Organisationseinstellungen (PATCH /api/org/settings, ab 2.13.0). Spalte existiert seit 170.
GRANT UPDATE (country) ON ccm.orgs TO ccm_app;
RESET ROLE;
