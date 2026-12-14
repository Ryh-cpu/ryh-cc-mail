-- Pilot-Tarif: alle eigenständigen Produktfunktionen an (Marketing bleibt zusätzlich durch orgs.marketing_enabled gesperrt,
-- KI bleibt aus, bis der Betreiber sie bewusst freischaltet). Ergänzt nur fehlende Schlüssel, überschreibt keine Betreiberentscheidung.
SET search_path = '';
SET ROLE ccm_owner;
UPDATE ccm.plans
   SET features = '{"campaigns": true, "automation": true, "events": true, "tracking": true, "custom_fields": true,
                    "segments": true, "forms": true, "mailboxes": true, "api_access": false, "ai": false}'::jsonb || features
 WHERE plan_id = 'pilot';
RESET ROLE;
