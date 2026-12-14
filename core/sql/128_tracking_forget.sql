-- Betroffenenrechte: Wird ein Kontakt gelöscht (auch über ccm.forget_contact), werden seine rohen Messereignisse
-- (tracking_events, Bezug über send_jobs.contact_id) mitgelöscht. Aggregierte Zähler enthalten keinen Personenbezug.
SET search_path = '';
SET ROLE ccm_owner;
CREATE OR REPLACE FUNCTION ccm.tracking_forget_contact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  DELETE FROM ccm.tracking_events e
   USING ccm.send_jobs j
   WHERE j.job_id = e.job_id AND j.org_id = OLD.org_id AND j.contact_id = OLD.contact_id;
  RETURN OLD;
END $f$;
DROP TRIGGER IF EXISTS contacts_tracking_forget ON ccm.contacts;
CREATE TRIGGER contacts_tracking_forget BEFORE DELETE ON ccm.contacts
  FOR EACH ROW EXECUTE FUNCTION ccm.tracking_forget_contact();
RESET ROLE;
