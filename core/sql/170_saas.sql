-- RyhCC Mail – Strang SaaS-Organisationsebene (Pilot SheSlays): Tarif-Berechtigungen vs. Sicherheits-/Einwilligungsschranken,
-- geschlossene Registrierung mit E-Mail-Bestätigung, Onboarding, eigene Rollen, Sicherheits- und Aufbewahrungsrichtlinien je
-- Organisation, Abrechnungsvorbereitung (Rechnungen, Zusatzpakete), Support, Systemmeldungen, Betreiber-Übersichten.
-- Grundsätze: docs/SAAS.md. Vertrag: api/fragments/saas.yaml.
--
-- Grundregel: Ein Tarif-Feature (ccm.org_feature) sagt nur „die Produktfunktion ist im Tarif enthalten“. Sicherheits- und
-- Einwilligungsschranken (sending_mode, marketing_enabled + Einwilligung, KI-Betreiberschalter + Schlüssel + Inhaber-Freigabe,
-- Tracking-Opt-in + Rechtsgrundlage) bleiben unabhängig davon bestehen und werden hier NICHT gelockert.
--
-- Eigene Rollen: Schlüssel 'c_<32 hex>' in ccm.role_permissions und ccm.memberships.role. Dadurch gelten alle bestehenden
-- Rechteprüfungen (session_resolve, enqueue_message, Kampagnen, Postfach, Automationen …) unverändert auch für eigene Rollen.
-- Eigene Rollen enthalten nur Rechte aus dem Katalog (Rechte von admin/sender/viewer ohne gesperrte Rechte) und nie mehr als
-- der Handelnde selbst hat; Trigger sichern das auch gegen direkte Schreibzugriffe ab.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- 1  Tarife: Pilot enthält alle entwickelten Produktfunktionen (Schranken bleiben!), Tarif 'trial' für Registrierungen
-- =====================================================================================================
UPDATE ccm.plans
   SET features = features || '{"campaigns": true, "automation": true, "events": true, "tracking": true, "custom_fields": true,
                                "segments": true, "forms": true, "mailboxes": true, "ai": true, "ab_tests": true, "polls": true,
                                "preference_center": true, "archive": true, "migration": true, "collab": true, "webmail": true,
                                "delegation": true, "retention": true, "support": true, "inbox": true, "attachments": true,
                                "contacts_import": true}'::jsonb
 WHERE plan_id = 'pilot';

INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, max_members, max_contacts, storage_bytes, daily_cap)
VALUES ('trial', 'Trial', 500,
        '{"campaigns": true, "automation": true, "events": true, "custom_fields": true, "segments": true, "forms": true,
          "inbox": true, "attachments": true, "contacts_import": true, "retention": true, "support": true, "collab": true,
          "tracking": false, "ai": false, "mailboxes": false, "webmail": false, "delegation": false, "migration": false,
          "ab_tests": false, "polls": false, "preference_center": false, "archive": false, "api_access": false}'::jsonb,
        3, 500, 1073741824, 50)
ON CONFLICT (plan_id) DO NOTHING;

-- Angaben aus der Registrierung
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS country text CHECK (country ~ '^[A-Z]{2}$');
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS org_kind text CHECK (org_kind IN ('business','freelancer','organisation','clubs','networks'));

-- =====================================================================================================
-- 2  Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['org.roles','org.security','org.retention','billing.read','billing.manage','support.write','support.read_org']),
  ('admin',  ARRAY['org.roles','org.security','billing.read','support.write','support.read_org']),
  ('sender', ARRAY['support.write']),
  ('viewer', ARRAY['support.write'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- 3  Eigene Rollen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.custom_roles (
  role_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  role_key text NOT NULL UNIQUE CHECK (role_key ~ '^c_[0-9a-f]{32}$'),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60 AND name !~ '[\x00-\x1f\x7f<>]'),
  description text CHECK (length(description) <= 300),
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS custom_roles_name ON ccm.custom_roles(org_id, lower(name));

ALTER TABLE ccm.memberships DROP CONSTRAINT IF EXISTS memberships_role_check;
ALTER TABLE ccm.memberships ADD CONSTRAINT memberships_role_check
  CHECK (role IN ('owner','admin','sender','viewer') OR role ~ '^c_[0-9a-f]{32}$');
ALTER TABLE ccm.role_permissions DROP CONSTRAINT IF EXISTS role_permissions_role_check;
ALTER TABLE ccm.role_permissions ADD CONSTRAINT role_permissions_role_check
  CHECK (role IN ('owner','admin','sender','viewer') OR role ~ '^c_[0-9a-f]{32}$');

-- Nie in eigenen Rollen: Rechteverwaltung, Sicherheit, Aufbewahrung, Abrechnung, Löschung/Export, KI-Freigabe,
-- Einwilligungs-/Sperrlisten-Pflege (Schutz der Empfänger) und Kontaktexport
CREATE OR REPLACE FUNCTION ccm.role_blocked_permissions() RETURNS text[] LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT ARRAY['org.delete','org.export','org.members','org.roles','org.security','org.retention','billing.read','billing.manage',
               'support.read_org','ai.settings','suppressions.manage','contacts.consent','contacts.export']::text[] $f$;

-- Katalog: Rechte von admin/sender/viewer ohne gesperrte (Rechte nur des owner sind damit nie zuweisbar)
CREATE OR REPLACE FUNCTION ccm.role_catalogue() RETURNS text[] LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ARRAY(SELECT DISTINCT p.permission FROM ccm.role_permissions p
                WHERE p.role IN ('admin','sender','viewer') AND NOT p.permission = ANY (ccm.role_blocked_permissions())
                ORDER BY 1) $f$;

CREATE OR REPLACE FUNCTION ccm.actor_perms(_org text, _actor uuid) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = ccm.actor_role(_org, _actor) ORDER BY 1) $f$;

CREATE OR REPLACE FUNCTION ccm.actor_has_perm(_org text, _actor uuid, _perm text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT _perm = ANY (ccm.actor_perms(_org, _actor)) $f$;

-- Mitgliedschaft mit eigener Rolle nur, wenn die Rolle zur selben Organisation gehört
CREATE OR REPLACE FUNCTION ccm.memberships_role_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NEW.role ~ '^c_' AND NOT EXISTS (SELECT 1 FROM ccm.custom_roles r WHERE r.role_key = NEW.role AND r.org_id = NEW.org_id) THEN
    PERFORM ccm.fail('invalid', '{"fields": {"role": "invalid"}}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS memberships_role_guard ON ccm.memberships;
CREATE TRIGGER memberships_role_guard BEFORE INSERT OR UPDATE OF role, org_id ON ccm.memberships
  FOR EACH ROW EXECUTE FUNCTION ccm.memberships_role_guard();

-- Rechte eigener Rollen: Rolle muss existieren, Recht muss im Katalog stehen (auch bei direktem SQL)
CREATE OR REPLACE FUNCTION ccm.role_permissions_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NEW.role ~ '^c_' THEN
    IF NOT EXISTS (SELECT 1 FROM ccm.custom_roles r WHERE r.role_key = NEW.role) THEN
      PERFORM ccm.fail('invalid', '{"fields": {"role": "invalid"}}');
    END IF;
    IF NOT NEW.permission = ANY (ccm.role_catalogue()) THEN
      PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('permissions', 'not_assignable'),
                                                     'permissions', jsonb_build_array(NEW.permission)));
    END IF;
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS role_permissions_guard ON ccm.role_permissions;
CREATE TRIGGER role_permissions_guard BEFORE INSERT OR UPDATE ON ccm.role_permissions
  FOR EACH ROW EXECUTE FUNCTION ccm.role_permissions_guard();

-- Anlegen (_id NULL) oder ändern. Nur owner/admin mit org.roles; Rechte ⊆ Katalog und ⊆ eigene Rechte des Handelnden.
CREATE OR REPLACE FUNCTION ccm.custom_role_save(_org text, _actor uuid, _id uuid, _name text, _perms text[], _description text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); mine text[]; cat text[] := ccm.role_catalogue(); bad text[];
        r ccm.custom_roles; p text[]; n text := btrim(coalesce(_name, '')); rid uuid;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  mine := ccm.actor_perms(_org, _actor);
  IF NOT 'org.roles' = ANY (mine) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _id IS NOT NULL THEN
    SELECT * INTO r FROM ccm.custom_roles x WHERE x.role_id = _id AND x.org_id = _org FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
    IF _name IS NULL THEN n := r.name; END IF;
    IF _perms IS NULL THEN
      p := ARRAY(SELECT x.permission FROM ccm.role_permissions x WHERE x.role = r.role_key ORDER BY 1);
    END IF;
  END IF;
  IF p IS NULL THEN p := ARRAY(SELECT DISTINCT x FROM unnest(coalesce(_perms, '{}'::text[])) x ORDER BY 1); END IF;
  IF length(n) < 1 OR length(n) > 60 OR n ~ '[\x00-\x1f\x7f<>]' OR lower(n) IN ('owner','admin','sender','viewer') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"name": "invalid"}}');
  END IF;
  IF _description IS NOT NULL AND length(_description) > 300 THEN
    PERFORM ccm.fail('invalid', '{"fields": {"description": "invalid"}}');
  END IF;
  IF cardinality(p) = 0 OR cardinality(p) > 100 THEN PERFORM ccm.fail('invalid', '{"fields": {"permissions": "required"}}'); END IF;
  bad := ARRAY(SELECT x FROM unnest(p) x WHERE NOT x = ANY (cat));
  IF cardinality(bad) > 0 THEN
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('permissions', 'not_assignable'), 'permissions', to_jsonb(bad)));
  END IF;
  bad := ARRAY(SELECT x FROM unnest(p) x WHERE NOT x = ANY (mine));
  IF cardinality(bad) > 0 THEN
    PERFORM ccm.fail('forbidden', jsonb_build_object('reason', 'exceeds_own_permissions', 'permissions', to_jsonb(bad)));
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.custom_roles x WHERE x.org_id = _org AND lower(x.name) = lower(n) AND x.role_id IS DISTINCT FROM _id) THEN
    PERFORM ccm.fail('conflict', '{"fields": {"name": "taken"}}');
  END IF;
  IF _id IS NULL THEN
    PERFORM 1 FROM ccm.orgs WHERE org_id = _org FOR UPDATE;
    IF (SELECT count(*) FROM ccm.custom_roles x WHERE x.org_id = _org) >= 50 THEN
      PERFORM ccm.fail('limit_reached', '{"kind": "custom_roles", "limit": 50}');
    END IF;
    rid := gen_random_uuid();
    INSERT INTO ccm.custom_roles(role_id, org_id, role_key, name, description, created_by, updated_by)
    VALUES (rid, _org, 'c_' || replace(rid::text, '-', ''), n, nullif(btrim(coalesce(_description, '')), ''), _actor, _actor)
    RETURNING * INTO r;
  ELSE
    UPDATE ccm.custom_roles x
       SET name = n, description = CASE WHEN _description IS NULL THEN x.description ELSE nullif(btrim(_description), '') END,
           updated_by = _actor, updated_at = now()
     WHERE x.role_id = _id RETURNING * INTO r;
  END IF;
  DELETE FROM ccm.role_permissions x WHERE x.role = r.role_key AND NOT x.permission = ANY (p);
  INSERT INTO ccm.role_permissions(role, permission) SELECT r.role_key, x FROM unnest(p) x ON CONFLICT DO NOTHING;
  RETURN jsonb_build_object('id', r.role_id, 'role_key', r.role_key, 'name', r.name, 'description', r.description,
                            'permissions', to_jsonb(p));
END $f$;

CREATE OR REPLACE FUNCTION ccm.custom_role_delete(_org text, _actor uuid, _id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); r ccm.custom_roles; n int;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') OR NOT ccm.actor_has_perm(_org, _actor, 'org.roles') THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  SELECT * INTO r FROM ccm.custom_roles x WHERE x.role_id = _id AND x.org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT count(*) INTO n FROM ccm.memberships m WHERE m.org_id = _org AND m.role = r.role_key;
  IF n > 0 THEN PERFORM ccm.fail('role_in_use', jsonb_build_object('members', n)); END IF;
  DELETE FROM ccm.role_permissions x WHERE x.role = r.role_key;
  DELETE FROM ccm.custom_roles x WHERE x.role_id = _id;
  RETURN jsonb_build_object('id', r.role_id, 'name', r.name);
END $f$;

-- Eigene Rolle einem Mitglied zuweisen. Inhaber behalten ihre Rolle (erst herabstufen, Letzter-Inhaber-Regel aus 040).
CREATE OR REPLACE FUNCTION ccm.custom_role_assign(_org text, _actor uuid, _id uuid, _user uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); mine text[]; r ccm.custom_roles; m ccm.memberships; bad text[];
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  mine := ccm.actor_perms(_org, _actor);
  IF NOT ('org.roles' = ANY (mine) AND 'org.members' = ANY (mine)) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO r FROM ccm.custom_roles x WHERE x.role_id = _id AND x.org_id = _org FOR SHARE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO m FROM ccm.memberships x WHERE x.org_id = _org AND x.user_id = _user FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.role = 'owner' THEN PERFORM ccm.fail('forbidden', '{"reason": "owner_role_fixed"}'); END IF;
  bad := ARRAY(SELECT x.permission FROM ccm.role_permissions x WHERE x.role = r.role_key AND NOT x.permission = ANY (mine));
  IF cardinality(bad) > 0 THEN
    PERFORM ccm.fail('forbidden', jsonb_build_object('reason', 'exceeds_own_permissions', 'permissions', to_jsonb(bad)));
  END IF;
  UPDATE ccm.memberships x SET role = r.role_key WHERE x.org_id = _org AND x.user_id = _user;
  RETURN jsonb_build_object('old_role', m.role, 'role', r.role_key, 'role_id', r.role_id);
END $f$;

-- =====================================================================================================
-- 4  Sicherheitsrichtlinien je Organisation
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.org_security (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  session_hours int NOT NULL DEFAULT 12 CHECK (session_hours BETWEEN 1 AND 720),
  allowed_domains text[] NOT NULL DEFAULT '{}' CHECK (cardinality(allowed_domains) <= 20),
  external_approval boolean NOT NULL DEFAULT false,
  attachment_policy text NOT NULL DEFAULT 'scan' CHECK (attachment_policy IN ('allow','scan','block_risky')),
  audit_retention_days int NOT NULL DEFAULT 365 CHECK (audit_retention_days BETWEEN 365 AND 3650),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());

-- Sitzungsprüfung wie 002, zusätzlich Höchstdauer je Organisation (org_security.session_hours, ab Anmeldung)
CREATE OR REPLACE FUNCTION ccm.session_resolve(_token_hash bytea)
RETURNS TABLE(user_id uuid, org_id text, role text, permissions text[], display_name text, email text, locale text, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  RETURN QUERY
  UPDATE ccm.sessions s SET last_seen = now()
    FROM ccm.users u, ccm.memberships m, ccm.orgs o
   WHERE s.token_hash = _token_hash AND s.expires_at > now() AND s.last_seen > now() - interval '2 hours'
     AND u.user_id = s.user_id AND u.status = 'active'
     AND m.user_id = s.user_id AND m.org_id = s.org_id AND m.status = 'active'
     AND o.org_id = s.org_id AND o.status IN ('onboarding','active','paused')
     AND s.created_at > now() - make_interval(hours => coalesce((SELECT x.session_hours FROM ccm.org_security x
                                                                   WHERE x.org_id = s.org_id), 720))
  RETURNING s.user_id, s.org_id, m.role,
            ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = m.role ORDER BY 1),
            u.display_name, u.email_norm, u.locale, s.expires_at;
END $f$;

-- Einladungen nur an erlaubte Domains (wenn gesetzt). Betreiber- und Registrierungseinladungen ausgenommen.
CREATE OR REPLACE FUNCTION ccm.invitations_domain_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d text[];
BEGIN
  IF NEW.created_by IS NULL THEN RETURN NEW; END IF;      -- Betreiber (invite.sh) und Registrierung
  SELECT x.allowed_domains INTO d FROM ccm.org_security x WHERE x.org_id = NEW.org_id;
  IF cardinality(d) > 0 AND NOT split_part(NEW.email_norm, '@', 2) = ANY (d) THEN
    PERFORM ccm.fail('invalid', '{"fields": {"email": "domain_not_allowed"}}');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS invitations_domain_guard ON ccm.invitations;
CREATE TRIGGER invitations_domain_guard BEFORE INSERT ON ccm.invitations FOR EACH ROW EXECUTE FUNCTION ccm.invitations_domain_guard();

-- Riskante Dateitypen (Office/OpenDocument-Container mit eingebetteten Objekten, CSV-Formeln). Ausführbares ist nie erlaubt.
CREATE OR REPLACE FUNCTION ccm.risky_extensions() RETURNS text[] LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT ARRAY['docx','xlsx','pptx','odt','ods','odp','csv','docm','xlsm','pptm']::text[] $f$;

CREATE OR REPLACE FUNCTION ccm.attachment_ext_allowed(_org text, _ext text) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN NOT (coalesce((SELECT x.attachment_policy FROM ccm.org_security x WHERE x.org_id = _org), 'scan') = 'block_risky'
              AND lower(coalesce(_ext, '')) = ANY (ccm.risky_extensions()));
END $f$;

-- =====================================================================================================
-- 5  Aufbewahrung
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.org_retention (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  trash_days int NOT NULL DEFAULT 30 CHECK (trash_days BETWEEN 1 AND 90),
  restore_days int NOT NULL DEFAULT 30 CHECK (restore_days BETWEEN 1 AND 90),
  mail_years int CHECK (mail_years BETWEEN 1 AND 30),
  campaign_years int CHECK (campaign_years BETWEEN 1 AND 30),
  legal_hold boolean NOT NULL DEFAULT false,
  legal_hold_reason text CHECK (length(legal_hold_reason) <= 200),
  delete_after text NOT NULL DEFAULT 'never' CHECK (delete_after IN ('never','archive','delete')),
  last_run_at timestamptz, last_result jsonb,
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (restore_days <= trash_days));

-- Papierkorb: Frist je Organisation (Standard 30 Tage), nichts bei rechtlicher Aufbewahrung (legal_hold). Sonst wie 050.
CREATE OR REPLACE FUNCTION ccm.mailbox_purge_due(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record; n int := 0; ok boolean;
BEGIN
  FOR r IN
    SELECT * FROM (
      SELECT 'conversation'::text AS kind, c.org_id, c.conversation_id AS id, c.trashed_at FROM ccm.conversations c
        LEFT JOIN ccm.org_retention rt ON rt.org_id = c.org_id
       WHERE c.folder = 'trash' AND c.trashed_at < now() - interval '1 day'
         AND c.trashed_at < now() - make_interval(days => coalesce(rt.trash_days, 30)) AND NOT coalesce(rt.legal_hold, false)
      UNION ALL
      SELECT 'message', m.org_id, m.message_id, m.trashed_at FROM ccm.messages m
        LEFT JOIN ccm.org_retention rt ON rt.org_id = m.org_id
       WHERE m.mailbox_folder = 'trash' AND m.trashed_at < now() - interval '1 day'
         AND m.trashed_at < now() - make_interval(days => coalesce(rt.trash_days, 30)) AND NOT coalesce(rt.legal_hold, false)
         AND m.state IN ('draft','sent','partially_failed','failed','cancelled')
         AND NOT ccm.mailbox_msg_too_recent(m.message_id)) x
     ORDER BY x.trashed_at LIMIT least(greatest(coalesce(_limit, 100), 1), 500)
  LOOP
    BEGIN
      IF r.kind = 'conversation' THEN ok := ccm.mailbox_drop_conversation(r.org_id, r.id);
      ELSE ok := ccm.mailbox_drop_message(r.org_id, r.id); END IF;
      IF ok THEN
        n := n + 1;
        PERFORM ccm.log(r.org_id, NULL, 'system', 'mailbox.purged', r.kind, r.id::text, '{}'::jsonb, NULL);
      END IF;
    EXCEPTION WHEN foreign_key_violation THEN
      NULL;   -- ein anderer Strang verweist noch darauf: bleibt im Papierkorb
    END;
  END LOOP;
  RETURN n;
END $f$;

-- Rechtliche Aufbewahrung: kein endgültiges Löschen von Unterhaltungen und versendeten Nachrichten (Entwürfe ausgenommen)
CREATE OR REPLACE FUNCTION ccm.retention_hold_guard() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.org_retention r WHERE r.org_id = OLD.org_id AND r.legal_hold) THEN
    IF TG_TABLE_NAME = 'messages' THEN
      IF TG_OP = 'DELETE' AND OLD.state = 'draft' THEN RETURN OLD; END IF;
      IF TG_OP = 'UPDATE' AND NOT (NEW.mailbox_folder = 'deleted' AND OLD.mailbox_folder <> 'deleted') THEN RETURN NEW; END IF;
    END IF;
    RAISE EXCEPTION 'ccm:legal_hold';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS retention_hold_guard ON ccm.conversations;
CREATE TRIGGER retention_hold_guard BEFORE DELETE ON ccm.conversations FOR EACH ROW EXECUTE FUNCTION ccm.retention_hold_guard();
DROP TRIGGER IF EXISTS retention_hold_guard ON ccm.messages;
CREATE TRIGGER retention_hold_guard BEFORE DELETE OR UPDATE OF mailbox_folder ON ccm.messages
  FOR EACH ROW EXECUTE FUNCTION ccm.retention_hold_guard();

-- Richtlinie anwenden (_dry: nur zählen). archive: Posteingang → Archiv; delete: Unterhaltungen/Nachrichten → Papierkorb
-- (endgültig nach trash_days über mailbox_purge_due), Kampagneninhalte leeren (Name, Kennzahlen, Versandnachweise bleiben).
-- Das Protokoll (ccm.audit, Hash-Kette) wird nie berührt.
CREATE OR REPLACE FUNCTION ccm.retention_apply(_org text, _dry boolean) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r ccm.org_retention; mc timestamptz; cc timestamptz; n_conv int := 0; n_msg int := 0; n_camp int := 0; n_trash int := 0;
        out jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO r FROM ccm.org_retention x WHERE x.org_id = _org;
  SELECT (SELECT count(*) FROM ccm.conversations c WHERE c.org_id = _org AND c.folder = 'trash'
             AND c.trashed_at < now() - make_interval(days => coalesce(r.trash_days, 30)))
       + (SELECT count(*) FROM ccm.messages m WHERE m.org_id = _org AND m.mailbox_folder = 'trash'
             AND m.trashed_at < now() - make_interval(days => coalesce(r.trash_days, 30)))
    INTO n_trash;
  IF r.org_id IS NULL OR r.delete_after = 'never' OR r.legal_hold THEN
    RETURN jsonb_build_object('mode', coalesce(r.delete_after, 'never'), 'legal_hold', coalesce(r.legal_hold, false), 'skipped', true,
                              'conversations', 0, 'messages', 0, 'campaigns', 0,
                              'trash_due', CASE WHEN coalesce(r.legal_hold, false) THEN 0 ELSE n_trash END, 'dry_run', _dry);
  END IF;
  IF r.mail_years IS NOT NULL THEN mc := now() - make_interval(years => r.mail_years); END IF;
  IF r.campaign_years IS NOT NULL THEN cc := now() - make_interval(years => r.campaign_years); END IF;
  IF mc IS NOT NULL THEN
    IF r.delete_after = 'archive' THEN
      IF _dry THEN
        SELECT count(*) INTO n_conv FROM ccm.conversations c WHERE c.org_id = _org AND c.folder = 'inbox' AND c.last_message_at < mc;
      ELSE
        UPDATE ccm.conversations c SET folder = 'archive' WHERE c.org_id = _org AND c.folder = 'inbox' AND c.last_message_at < mc;
        GET DIAGNOSTICS n_conv = ROW_COUNT;
      END IF;
    ELSE
      IF _dry THEN
        SELECT count(*) INTO n_conv FROM ccm.conversations c
         WHERE c.org_id = _org AND c.folder IN ('inbox','archive','spam') AND c.last_message_at < mc;
        SELECT count(*) INTO n_msg FROM ccm.messages m
         WHERE m.org_id = _org AND m.mailbox_folder = 'main' AND m.created_at < mc
           AND m.state IN ('draft','sent','partially_failed','failed','cancelled');
      ELSE
        UPDATE ccm.conversations c SET folder = 'trash'
         WHERE c.org_id = _org AND c.folder IN ('inbox','archive','spam') AND c.last_message_at < mc;
        GET DIAGNOSTICS n_conv = ROW_COUNT;
        UPDATE ccm.messages m SET mailbox_folder = 'trash', trashed_at = now()
         WHERE m.org_id = _org AND m.mailbox_folder = 'main' AND m.created_at < mc
           AND m.state IN ('draft','sent','partially_failed','failed','cancelled');
        GET DIAGNOSTICS n_msg = ROW_COUNT;
      END IF;
    END IF;
  END IF;
  IF cc IS NOT NULL AND r.delete_after = 'delete' THEN
    IF _dry THEN
      SELECT count(*) INTO n_camp FROM ccm.campaigns k
       WHERE k.org_id = _org AND k.status IN ('sent','cancelled') AND coalesce(k.finished_at, k.updated_at) < cc
         AND (k.subject <> '' OR k.preheader <> '' OR k.body_html <> '' OR k.locale_variants <> '{}'::jsonb);
    ELSE
      UPDATE ccm.campaigns k SET subject = '', preheader = '', body_html = '', locale_variants = '{}'::jsonb, updated_at = now()
       WHERE k.org_id = _org AND k.status IN ('sent','cancelled') AND coalesce(k.finished_at, k.updated_at) < cc
         AND (k.subject <> '' OR k.preheader <> '' OR k.body_html <> '' OR k.locale_variants <> '{}'::jsonb);
      GET DIAGNOSTICS n_camp = ROW_COUNT;
    END IF;
  END IF;
  out := jsonb_build_object('mode', r.delete_after, 'legal_hold', false, 'skipped', false, 'conversations', n_conv,
                            'messages', n_msg, 'campaigns', n_camp, 'trash_due', n_trash, 'dry_run', _dry,
                            'mail_cutoff', mc, 'campaign_cutoff', cc);
  IF NOT _dry THEN
    UPDATE ccm.org_retention x SET last_run_at = now(), last_result = out WHERE x.org_id = _org;
    IF n_conv + n_msg + n_camp > 0 THEN
      PERFORM ccm.log(_org, NULL, 'system', 'retention.applied', 'org', _org,
                      jsonb_build_object('mode', r.delete_after, 'conversations', n_conv, 'messages', n_msg, 'campaigns', n_camp), NULL);
    END IF;
  END IF;
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.retention_preview(_org text) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$ SELECT ccm.retention_apply(_org, true) $f$;

-- Worker: fällige Organisationen (höchstens einmal je ~20 h). -> Zahl geänderter Einträge
CREATE OR REPLACE FUNCTION ccm.retention_round(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o text; res jsonb; n int := 0;
BEGIN
  FOR o IN SELECT r.org_id FROM ccm.org_retention r JOIN ccm.orgs g ON g.org_id = r.org_id
            WHERE r.delete_after <> 'never' AND NOT r.legal_hold AND g.status <> 'ended'
              AND (r.last_run_at IS NULL OR r.last_run_at < now() - interval '20 hours')
            ORDER BY r.last_run_at NULLS FIRST LIMIT least(greatest(coalesce(_limit, 20), 1), 200)
  LOOP
    res := ccm.retention_apply(o, false);
    n := n + coalesce((res->>'conversations')::int, 0) + coalesce((res->>'messages')::int, 0) + coalesce((res->>'campaigns')::int, 0);
  END LOOP;
  RETURN n;
END $f$;

-- =====================================================================================================
-- 6  Onboarding
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.onboarding (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  steps jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(steps) = 'object' AND octet_length(steps::text) <= 4000),
  later text[] NOT NULL DEFAULT '{}' CHECK (cardinality(later) <= 20),
  data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(data) = 'object' AND octet_length(data::text) <= 16000),
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- 7  Registrierung (geschlossen, CCM_SIGNUP_OPEN): ausstehende Anmeldungen, reservierte Namen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.reserved_slugs (
  slug text PRIMARY KEY CHECK (slug = lower(slug)),
  reason text NOT NULL DEFAULT 'system' CHECK (reason IN ('system','brand','abuse')));
INSERT INTO ccm.reserved_slugs(slug, reason)
SELECT s, 'system' FROM unnest(ARRAY[
  'admin','administrator','api','app','apps','auth','login','logout','signup','register','registration','www','mail','email',
  'smtp','imap','pop','pop3','mx','webmail','support','help','status','billing','pay','payment','operator','operators','ops',
  'root','system','sys','security','abuse','postmaster','hostmaster','webmaster','noreply','no-reply','invite','invitations',
  'brand','static','assets','cdn','docs','blog','legal','privacy','terms','impressum','dashboard','settings','org','orgs',
  'tenant','tenants','internal','staging','dev','test','demo','null','undefined','product','select-org','onboarding','hooks',
  'healthz','trial','pilot']) s
ON CONFLICT DO NOTHING;
INSERT INTO ccm.reserved_slugs(slug, reason)
SELECT s, 'brand' FROM unnest(ARRAY['ryh','ryhcc','ryhpay','beryh','ccmail','ccm','ryh-identity','identity','zitadel']) s
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS ccm.signups (
  signup_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email_norm text NOT NULL CHECK (length(email_norm) <= 254 AND email_norm = lower(btrim(email_norm))),
  slug text NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,39}$'),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(payload::text) <= 20000),
  token_hash bytea NOT NULL UNIQUE,          -- sha256 des Bestätigungstokens; das Token selbst wird nie gespeichert
  ip_prefix inet,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','verified','expired','superseded')),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours',
  verified_at timestamptz,
  org_id text);
CREATE UNIQUE INDEX IF NOT EXISTS signups_pending_slug ON ccm.signups(slug) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS signups_ip ON ccm.signups(ip_prefix, created_at);

CREATE OR REPLACE FUNCTION ccm.signup_slug_check(_slug text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s text := lower(btrim(coalesce(_slug, '')));
BEGIN
  IF length(s) > 40 OR s !~ '^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$' OR s ~ '--' THEN
    RETURN jsonb_build_object('value', left(s, 40), 'available', false, 'reason', 'invalid_format');
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.reserved_slugs r WHERE r.slug = s) OR s ~ '^xn-' THEN
    RETURN jsonb_build_object('value', s, 'available', false, 'reason', 'reserved');
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = s)
     OR EXISTS (SELECT 1 FROM ccm.signups x WHERE x.slug = s AND x.status = 'pending' AND x.expires_at > now()) THEN
    RETURN jsonb_build_object('value', s, 'available', false, 'reason', 'taken');
  END IF;
  RETURN jsonb_build_object('value', s, 'available', true, 'reason', NULL);
END $f$;

CREATE OR REPLACE FUNCTION ccm.signup_create(_email text, _slug text, _payload jsonb, _token_hash bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE e text := lower(btrim(coalesce(_email, ''))); chk jsonb; id uuid;
BEGIN
  UPDATE ccm.signups SET status = 'expired' WHERE status = 'pending' AND expires_at <= now();
  IF length(e) > 254 OR e !~ '^[a-z0-9._%+''-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$' THEN
    PERFORM ccm.fail('invalid', '{"fields": {"email": "invalid"}}');
  END IF;
  IF _ip IS NOT NULL AND (SELECT count(*) FROM ccm.signups x WHERE x.ip_prefix = _ip AND x.created_at > now() - interval '1 day') >= 20 THEN
    PERFORM ccm.fail('rate_limited');
  END IF;
  -- erneute Registrierung derselben Adresse ersetzt die offene
  UPDATE ccm.signups SET status = 'superseded' WHERE status = 'pending' AND email_norm = e;
  chk := ccm.signup_slug_check(_slug);
  IF NOT (chk->>'available')::boolean THEN
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('org.slug', chk->>'reason')));
  END IF;
  INSERT INTO ccm.signups(email_norm, slug, payload, token_hash, ip_prefix)
  VALUES (e, chk->>'value', coalesce(_payload, '{}'::jsonb), _token_hash, _ip) RETURNING signup_id INTO id;
  RETURN jsonb_build_object('signup_id', id);
END $f$;

-- Bestätigung: Organisation anlegen (onboarding, Versand gesperrt, Marketing aus, Tarif _plan) und Inhaber-Einladung an die
-- bestätigte Adresse (Bindung wie jede Einladung: verifizierte gleiche E-Mail in Ryh Identity).
CREATE OR REPLACE FUNCTION ccm.signup_verify(_token_hash bytea, _invite_hash bytea, _plan text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.signups; p jsonb; o jsonb; pl text; inv uuid; later text[];
BEGIN
  SELECT * INTO s FROM ccm.signups x WHERE x.token_hash = _token_hash FOR UPDATE;
  IF NOT FOUND OR s.status <> 'pending' OR s.expires_at <= now() THEN PERFORM ccm.fail('signup_invalid'); END IF;
  IF EXISTS (SELECT 1 FROM ccm.orgs g WHERE g.org_id = s.slug) THEN PERFORM ccm.fail('slug_taken'); END IF;
  SELECT x.plan_id INTO pl FROM ccm.plans x WHERE x.plan_id = _plan AND x.active;
  IF pl IS NULL THEN PERFORM ccm.fail('invalid', '{"fields": {"plan": "invalid"}}'); END IF;
  p := s.payload; o := coalesce(p->'org', '{}'::jsonb);
  INSERT INTO ccm.orgs(org_id, name, display_name, status, sending_mode, marketing_enabled, inbox_enabled, default_locale,
                       primary_color, secondary_color, timezone, legal_name, legal_address, plan_id, country, org_kind)
  VALUES (s.slug, left(coalesce(nullif(o->>'legal_name', ''), o->>'display_name'), 120), o->>'display_name', 'onboarding', 'locked',
          false, false, coalesce(o->>'default_locale', 'en'), coalesce(o->>'primary_color', '#0a7fd6'), o->>'secondary_color',
          coalesce(o->>'timezone', 'Asia/Ho_Chi_Minh'), o->>'legal_name', o->>'address', pl, o->>'country', o->>'kind');
  INSERT INTO ccm.org_limits(org_id) VALUES (s.slug);
  later := ARRAY(SELECT jsonb_array_elements_text(CASE WHEN jsonb_typeof(p->'later') = 'array' THEN p->'later' ELSE '[]'::jsonb END));
  INSERT INTO ccm.onboarding(org_id, later, data)
  VALUES (s.slug, later, jsonb_strip_nulls(jsonb_build_object('sender', o->'sender', 'domain', o->'domain', 'migration', p->'migration',
                                                              'invites', p->'invites', 'source', 'signup')));
  INSERT INTO ccm.invitations(org_id, email_norm, role, token_hash, created_by, created_by_label)
  VALUES (s.slug, s.email_norm, 'owner', _invite_hash, NULL, 'signup') RETURNING invitation_id INTO inv;
  UPDATE ccm.signups SET status = 'verified', verified_at = now(), org_id = s.slug, payload = '{}'::jsonb WHERE signup_id = s.signup_id;
  PERFORM ccm.log(s.slug, NULL, 'signup', 'org.created', 'org', s.slug, jsonb_build_object('plan', pl, 'kind', o->>'kind'), _ip);
  RETURN jsonb_build_object('org_id', s.slug, 'display_name', o->>'display_name', 'invitation_id', inv, 'plan_id', pl);
END $f$;

-- =====================================================================================================
-- 8  Abrechnung: Rechnungen (von RyhPay), Zusatzpakete (Betreiber), Anträge
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.invoices (
  invoice_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  external_ref text NOT NULL UNIQUE CHECK (length(external_ref) BETWEEN 1 AND 100),   -- Rechnungs-ID in RyhPay
  number text CHECK (length(number) <= 60),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
  status text NOT NULL CHECK (status IN ('draft','open','paid','void','uncollectible')),
  period_start date, period_end date,
  issued_at timestamptz, due_at timestamptz,
  pdf bytea CHECK (octet_length(pdf) <= 5242880),
  pdf_sha256 bytea,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS invoices_org ON ccm.invoices(org_id, coalesce(issued_at, created_at) DESC);

CREATE TABLE IF NOT EXISTS ccm.addons (
  addon_id text PRIMARY KEY CHECK (addon_id ~ '^[a-z][a-z0-9_-]{1,39}$'),
  name jsonb NOT NULL CHECK (jsonb_typeof(name) = 'object' AND name ? 'en' AND octet_length(name::text) <= 1000),
  description jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(description) = 'object' AND octet_length(description::text) <= 4000),
  active boolean NOT NULL DEFAULT true,
  sort int NOT NULL DEFAULT 100,
  price_ref text CHECK (length(price_ref) <= 100),        -- RyhPay-Produkt/Preis-ID (opak, nie an Mandanten)
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS ccm.org_addons (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  addon_id text NOT NULL REFERENCES ccm.addons(addon_id),
  status text NOT NULL CHECK (status IN ('active','cancelled')),
  activated_at timestamptz, activated_by text, cancelled_at timestamptz,
  PRIMARY KEY (org_id, addon_id));

ALTER TABLE ccm.change_requests DROP CONSTRAINT IF EXISTS change_requests_kind_check;
ALTER TABLE ccm.change_requests ADD CONSTRAINT change_requests_kind_check
  CHECK (kind IN ('sender_change','plan_change','org_deletion','addon_request'));
-- je Zusatzpaket ein offener Antrag (für andere Arten unverändert einer je Art)
DROP INDEX IF EXISTS ccm.change_requests_one_pending;
CREATE UNIQUE INDEX IF NOT EXISTS change_requests_one_pending_v2
  ON ccm.change_requests(org_id, kind, (coalesce(payload->>'addon_id', ''))) WHERE status = 'pending';

-- Abrechnungsereignisse: Zusatzpakete (beantragt/aktiviert); Monatsverbrauch bleibt einer je Organisation und Monat
ALTER TABLE ccm.billing_events ADD COLUMN IF NOT EXISTS addon_id text;
ALTER TABLE ccm.billing_events DROP CONSTRAINT IF EXISTS billing_events_kind_check;
ALTER TABLE ccm.billing_events ADD CONSTRAINT billing_events_kind_check CHECK (kind IN ('emails_sent','addon_requested','addon_activated'));
ALTER TABLE ccm.billing_events DROP CONSTRAINT IF EXISTS billing_events_org_id_period_kind_key;
CREATE UNIQUE INDEX IF NOT EXISTS billing_events_usage_month ON ccm.billing_events(org_id, period, kind) WHERE kind = 'emails_sent';

CREATE OR REPLACE FUNCTION ccm.addon_request(_org text, _actor uuid, _addon text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.addons; rid uuid; o ccm.orgs;
BEGIN
  IF NOT ccm.org_guard(_org) OR NOT ccm.actor_has_perm(_org, _actor, 'billing.manage') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.addons x WHERE x.addon_id = _addon AND x.active;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO o FROM ccm.orgs x WHERE x.org_id = _org FOR UPDATE;
  IF EXISTS (SELECT 1 FROM ccm.org_addons x WHERE x.org_id = _org AND x.addon_id = _addon AND x.status = 'active') THEN
    PERFORM ccm.fail('addon_active');
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.change_requests x WHERE x.org_id = _org AND x.kind = 'addon_request' AND x.status = 'pending'
               AND x.payload->>'addon_id' = _addon) THEN
    PERFORM ccm.fail('request_exists');
  END IF;
  INSERT INTO ccm.change_requests(org_id, kind, payload, requested_by)
  VALUES (_org, 'addon_request', jsonb_build_object('addon_id', _addon), _actor) RETURNING request_id INTO rid;
  INSERT INTO ccm.billing_events(org_id, period, kind, quantity, plan_id, price_ref, billing_ref, idempotency_key, addon_id)
  VALUES (_org, date_trunc('month', now() AT TIME ZONE 'UTC')::date, 'addon_requested', 1, o.plan_id, a.price_ref, o.billing_ref,
          _org || ':addon_requested:' || rid::text, _addon);
  RETURN jsonb_build_object('request_id', rid, 'addon_id', _addon, 'status', 'pending');
END $f$;

-- Betreiber entscheidet über /api/admin/change-requests/{id}/decide (090) bzw. ccm.change_request_apply (040):
-- angewendet → Zusatzpaket aktiv + Abrechnungsereignis 'addon_activated'
CREATE OR REPLACE FUNCTION ccm.addon_request_applied() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NEW.kind = 'addon_request' AND NEW.status = 'applied' AND OLD.status = 'pending' THEN
    INSERT INTO ccm.org_addons(org_id, addon_id, status, activated_at, activated_by)
    VALUES (NEW.org_id, NEW.payload->>'addon_id', 'active', now(), NEW.decided_by)
    ON CONFLICT (org_id, addon_id) DO UPDATE SET status = 'active', activated_at = now(), activated_by = EXCLUDED.activated_by,
                                                 cancelled_at = NULL;
    INSERT INTO ccm.billing_events(org_id, period, kind, quantity, plan_id, price_ref, billing_ref, idempotency_key, addon_id)
    SELECT NEW.org_id, date_trunc('month', now() AT TIME ZONE 'UTC')::date, 'addon_activated', 1, o.plan_id, a.price_ref, o.billing_ref,
           NEW.org_id || ':addon_activated:' || NEW.request_id::text, a.addon_id
      FROM ccm.orgs o, ccm.addons a WHERE o.org_id = NEW.org_id AND a.addon_id = NEW.payload->>'addon_id'
    ON CONFLICT (idempotency_key) DO NOTHING;
  END IF;
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS change_requests_addon ON ccm.change_requests;
CREATE TRIGGER change_requests_addon AFTER UPDATE OF status ON ccm.change_requests
  FOR EACH ROW EXECUTE FUNCTION ccm.addon_request_applied();

-- Nur Betreiber (psql/Skript, nicht ccm_app/ccm_worker): Rechnung aus RyhPay übernehmen bzw. aktualisieren
CREATE OR REPLACE FUNCTION ccm.invoice_upsert(_org text, _ref text, _number text, _title text, _status text, _period_start date,
                                              _period_end date, _issued_at timestamptz, _due_at timestamptz, _pdf bytea)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE id uuid;
BEGIN
  IF session_user IN ('ccm_app','ccm_worker') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = _org) THEN PERFORM ccm.fail('not_found'); END IF;
  INSERT INTO ccm.invoices AS i (org_id, external_ref, number, title, status, period_start, period_end, issued_at, due_at, pdf, pdf_sha256)
  VALUES (_org, _ref, _number, _title, _status, _period_start, _period_end, _issued_at, _due_at, _pdf,
          CASE WHEN _pdf IS NULL THEN NULL ELSE public.digest(_pdf, 'sha256') END)
  ON CONFLICT (external_ref) DO UPDATE
     SET number = EXCLUDED.number, title = EXCLUDED.title, status = EXCLUDED.status, period_start = EXCLUDED.period_start,
         period_end = EXCLUDED.period_end, issued_at = EXCLUDED.issued_at, due_at = EXCLUDED.due_at,
         pdf = coalesce(EXCLUDED.pdf, i.pdf), pdf_sha256 = coalesce(EXCLUDED.pdf_sha256, i.pdf_sha256), updated_at = now()
   WHERE i.org_id = EXCLUDED.org_id
  RETURNING i.invoice_id INTO id;
  IF id IS NULL THEN PERFORM ccm.fail('conflict', '{"reason": "external_ref_other_org"}'); END IF;
  PERFORM ccm.log(_org, NULL, 'operator', 'billing.invoice_recorded', 'invoice', id::text, jsonb_build_object('status', _status), NULL);
  RETURN id;
END $f$;

-- Nur Betreiber: Zusatzpaket im Katalog anlegen/ändern (keine Preise, nur opake RyhPay-Referenz)
CREATE OR REPLACE FUNCTION ccm.addon_put(_id text, _name jsonb, _description jsonb, _active boolean, _sort int, _price_ref text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF session_user IN ('ccm_app','ccm_worker') THEN PERFORM ccm.fail('forbidden'); END IF;
  INSERT INTO ccm.addons AS a (addon_id, name, description, active, sort, price_ref)
  VALUES (_id, _name, coalesce(_description, '{}'::jsonb), coalesce(_active, true), coalesce(_sort, 100), _price_ref)
  ON CONFLICT (addon_id) DO UPDATE SET name = EXCLUDED.name, description = EXCLUDED.description, active = EXCLUDED.active,
                                       sort = EXCLUDED.sort, price_ref = EXCLUDED.price_ref, updated_at = now();
END $f$;

-- =====================================================================================================
-- 9  Support
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.support_tickets (
  ticket_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  created_by uuid NOT NULL,
  subject text NOT NULL CHECK (length(btrim(subject)) BETWEEN 1 AND 200 AND subject !~ '[\r\n]'),
  message text NOT NULL CHECK (length(btrim(message)) BETWEEN 1 AND 5000),
  context jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(context) = 'object' AND octet_length(context::text) <= 2000),
  page text CHECK (length(page) <= 300),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','closed')),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz);
CREATE INDEX IF NOT EXISTS support_tickets_org ON ccm.support_tickets(org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS support_tickets_status ON ccm.support_tickets(status, updated_at DESC);

CREATE TABLE IF NOT EXISTS ccm.support_replies (
  reply_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  ticket_id uuid NOT NULL REFERENCES ccm.support_tickets(ticket_id) ON DELETE CASCADE,
  author text NOT NULL CHECK (author IN ('user','operator')),
  author_user uuid, operator_id uuid,
  body text NOT NULL CHECK (length(btrim(body)) BETWEEN 1 AND 5000),
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS support_replies_ticket ON ccm.support_replies(ticket_id, created_at);

-- =====================================================================================================
-- 10 Systemmeldungen (Betreiber → Mandanten), Worker-Lebenszeichen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.system_notices (
  notice_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 120),
  body text NOT NULL DEFAULT '' CHECK (length(body) <= 2000),
  severity text NOT NULL CHECK (severity IN ('info','warning','critical')),
  org_ids text[] CHECK (org_ids IS NULL OR cardinality(org_ids) BETWEEN 1 AND 100),   -- NULL = alle Organisationen
  starts_at timestamptz NOT NULL DEFAULT now(),
  ends_at timestamptz,
  active boolean NOT NULL DEFAULT true,
  created_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at IS NULL OR ends_at > starts_at));

CREATE TABLE IF NOT EXISTS ccm.worker_heartbeats (
  worker text PRIMARY KEY CHECK (worker ~ '^[a-z][a-z0-9_.-]{0,39}$'),
  last_seen timestamptz NOT NULL DEFAULT now(),
  beats bigint NOT NULL DEFAULT 1);

CREATE OR REPLACE FUNCTION ccm.worker_beat(_worker text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  INSERT INTO ccm.worker_heartbeats AS w (worker) VALUES (_worker)
  ON CONFLICT (worker) DO UPDATE SET last_seen = now(), beats = w.beats + 1 $f$;

-- Meldungen für eine Organisation (aktiv, im Zeitfenster, alle oder gezielt)
CREATE OR REPLACE FUNCTION ccm.notices_for(_org text) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  RETURN coalesce((SELECT jsonb_agg(jsonb_build_object('id', n.notice_id, 'title', n.title, 'body', n.body, 'severity', n.severity,
                                                       'starts_at', n.starts_at, 'ends_at', n.ends_at)
                                    ORDER BY CASE n.severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, n.starts_at DESC)
                     FROM ccm.system_notices n
                    WHERE n.active AND n.starts_at <= now() AND (n.ends_at IS NULL OR n.ends_at > now())
                      AND (n.org_ids IS NULL OR _org = ANY (n.org_ids))), '[]'::jsonb);
END $f$;

-- Aufräumen: abgelaufene Registrierungen, erledigte nach 30 Tagen löschen (enthalten personenbezogene Angaben)
CREATE OR REPLACE FUNCTION ccm.saas_housekeeping() RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a int; b int;
BEGIN
  UPDATE ccm.signups SET status = 'expired', payload = '{}'::jsonb WHERE status = 'pending' AND expires_at <= now();
  GET DIAGNOSTICS a = ROW_COUNT;
  DELETE FROM ccm.signups WHERE status <> 'pending' AND created_at < now() - interval '30 days';
  GET DIAGNOSTICS b = ROW_COUNT;
  RETURN a + b;
END $f$;

-- =====================================================================================================
-- 11 Betreiber-Übersichten (Prüfung und Protokoll wie 090: ccm.op_auth, ccm.op_log)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.admin_quotas(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object(
      'org_id', o.org_id, 'display_name', o.display_name, 'status', o.status, 'plan_id', o.plan_id,
      'members', jsonb_build_object('used', (SELECT count(*) FROM ccm.memberships m WHERE m.org_id = o.org_id AND m.status = 'active')
                                          + (SELECT count(*) FROM ccm.invitations i WHERE i.org_id = o.org_id AND i.status = 'pending'
                                                                                  AND i.expires_at > now()),
                                    'cap', p.max_members),
      'contacts', jsonb_build_object('used', (SELECT count(*) FROM ccm.contacts c WHERE c.org_id = o.org_id), 'cap', p.max_contacts),
      'storage_bytes', jsonb_build_object('used', (SELECT coalesce(sum(a.size), 0) FROM ccm.attachments a WHERE a.org_id = o.org_id)
                                                + (SELECT coalesce(sum(b.quota_bytes), 0) FROM ccm.mailboxes b
                                                    WHERE b.org_id = o.org_id AND b.status <> 'deleted'),
                                          'cap', p.storage_bytes),
      'emails_month', jsonb_build_object('used', l.used_month, 'cap', l.monthly_cap),
      'emails_today', jsonb_build_object('used', l.used_today, 'cap', l.daily_cap)) ORDER BY o.org_id), '[]'::jsonb)
    INTO out
    FROM ccm.orgs o JOIN ccm.plans p ON p.plan_id = o.plan_id LEFT JOIN LATERAL ccm.limits_of(o.org_id) l ON true
   WHERE o.status <> 'ended';
  PERFORM ccm.op_log(op, 'view.quotas', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_subscriptions(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object(
      'org_id', o.org_id, 'display_name', o.display_name, 'status', o.status, 'plan_id', o.plan_id, 'plan_name', p.name,
      'billing_ref', o.billing_ref,
      'addons', coalesce((SELECT jsonb_agg(x.addon_id ORDER BY x.addon_id) FROM ccm.org_addons x
                           WHERE x.org_id = o.org_id AND x.status = 'active'), '[]'::jsonb),
      'pending_requests', (SELECT count(*) FROM ccm.change_requests r WHERE r.org_id = o.org_id AND r.status = 'pending'),
      'last_invoice', (SELECT jsonb_build_object('status', i.status, 'period_end', i.period_end, 'issued_at', i.issued_at)
                         FROM ccm.invoices i WHERE i.org_id = o.org_id ORDER BY coalesce(i.issued_at, i.created_at) DESC LIMIT 1),
      'renews_at', (SELECT max(i.period_end) + 1 FROM ccm.invoices i WHERE i.org_id = o.org_id AND i.status IN ('open','paid')),
      'created_at', o.created_at) ORDER BY o.org_id), '[]'::jsonb)
    INTO out FROM ccm.orgs o JOIN ccm.plans p ON p.plan_id = o.plan_id;
  PERFORM ccm.op_log(op, 'view.subscriptions', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Versand- (Resend) und Postfach-Domains (Mailcow) gemeinsam
CREATE OR REPLACE FUNCTION ccm.admin_domain_overview(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(d ORDER BY d->>'domain', d->>'kind'), '[]'::jsonb) INTO out FROM (
    SELECT jsonb_build_object('kind', 'sending', 'id', s.sender_id, 'org_id', s.org_id, 'org_display_name', o.display_name,
                              'domain', s.domain, 'status', s.domain_status, 'purpose', 'marketing_and_regular',
                              'sync_state', NULL, 'created_at', s.created_at) AS d
      FROM ccm.sender_identities s JOIN ccm.orgs o ON o.org_id = s.org_id
    UNION ALL
    SELECT jsonb_build_object('kind', 'mail', 'id', m.domain_id, 'org_id', m.org_id, 'org_display_name', o.display_name,
                              'domain', m.domain, 'status', m.status, 'purpose', m.purpose, 'sync_state', m.sync_state,
                              'last_check', m.last_check_overall, 'created_at', m.created_at)
      FROM ccm.mail_domains m JOIN ccm.orgs o ON o.org_id = m.org_id WHERE m.deleted_at IS NULL) x(d);
  PERFORM ccm.op_log(op, 'view.domain_overview', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_health(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  out := jsonb_build_object(
    'now', now(),
    'send_queue', jsonb_build_object(
        'due', (SELECT count(*) FROM ccm.send_jobs j WHERE j.status = 'queued' AND j.next_attempt_at <= now()),
        'sending', (SELECT count(*) FROM ccm.send_jobs j WHERE j.status = 'sending'),
        'oldest_due_seconds', (SELECT extract(epoch FROM now() - min(j.next_attempt_at))::int FROM ccm.send_jobs j
                                WHERE j.status = 'queued' AND j.next_attempt_at <= now())),
    'system_mails', jsonb_build_object(
        'due', (SELECT count(*) FROM ccm.system_mails m WHERE m.status = 'queued' AND m.next_attempt_at <= now()),
        'oldest_due_seconds', (SELECT extract(epoch FROM now() - min(m.next_attempt_at))::int FROM ccm.system_mails m
                                WHERE m.status = 'queued' AND m.next_attempt_at <= now())),
    'workers', coalesce((SELECT jsonb_agg(jsonb_build_object('worker', w.worker, 'last_seen', w.last_seen,
                                                             'age_seconds', extract(epoch FROM now() - w.last_seen)::int))
                           FROM ccm.worker_heartbeats w), '[]'::jsonb),
    'errors_24h', coalesce((SELECT jsonb_object_agg(e.component, e.n) FROM (
                              SELECT component, sum(count)::int AS n FROM ccm.ops_events
                               WHERE level = 'error' AND last_seen > now() - interval '24 hours' GROUP BY component) e), '{}'::jsonb),
    'warnings_24h', coalesce((SELECT jsonb_object_agg(e.component, e.n) FROM (
                              SELECT component, sum(count)::int AS n FROM ccm.ops_events
                               WHERE level = 'warn' AND last_seen > now() - interval '24 hours' GROUP BY component) e), '{}'::jsonb),
    'paused_orgs', (SELECT count(*) FROM ccm.org_limits l WHERE l.paused_reason IS NOT NULL),
    'mail_sync_errors', (SELECT count(*) FROM ccm.mail_domains d WHERE d.sync_state = 'error' AND d.deleted_at IS NULL)
                      + (SELECT count(*) FROM ccm.mailboxes b WHERE b.sync_state = 'error'),
    'support_open', (SELECT count(*) FROM ccm.support_tickets t WHERE t.status = 'open'));
  PERFORM ccm.op_log(op, 'view.health', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- Systemmeldungen verwalten
CREATE OR REPLACE FUNCTION ccm.admin_notices(_tok bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(to_jsonb(n) ORDER BY n.created_at DESC), '[]'::jsonb) INTO out FROM ccm.system_notices n;
  PERFORM ccm.op_log(op, 'view.notices', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

-- _id NULL = anlegen. _d: title, body, severity, org_ids (null = alle), starts_at, ends_at, active
CREATE OR REPLACE FUNCTION ccm.admin_notice_put(_tok bytea, _id uuid, _d jsonb, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true); n ccm.system_notices; orgs text[]; bad text[];
BEGIN
  IF _id IS NOT NULL THEN
    SELECT * INTO n FROM ccm.system_notices x WHERE x.notice_id = _id FOR UPDATE;
    IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  END IF;
  IF _id IS NULL OR _d ? 'title' THEN n.title := ccm.op_text(_d->>'title', 1, 120, 'title'); END IF;
  IF _id IS NULL OR _d ? 'body' THEN n.body := coalesce(ccm.op_text(coalesce(_d->>'body', ''), 0, 2000, 'body'), ''); END IF;
  IF _id IS NULL OR _d ? 'severity' THEN
    IF coalesce(_d->>'severity', '') NOT IN ('info','warning','critical') THEN
      PERFORM ccm.fail('invalid', '{"fields": {"severity": "invalid"}}');
    END IF;
    n.severity := _d->>'severity';
  END IF;
  IF _id IS NULL OR _d ? 'org_ids' THEN
    IF _d->'org_ids' IS NULL OR jsonb_typeof(_d->'org_ids') = 'null' THEN
      n.org_ids := NULL;
    ELSIF jsonb_typeof(_d->'org_ids') <> 'array' OR jsonb_array_length(_d->'org_ids') NOT BETWEEN 1 AND 100 THEN
      PERFORM ccm.fail('invalid', '{"fields": {"org_ids": "invalid"}}');
    ELSE
      orgs := ARRAY(SELECT DISTINCT x FROM jsonb_array_elements_text(_d->'org_ids') x ORDER BY 1);
      bad := ARRAY(SELECT x FROM unnest(orgs) x WHERE NOT EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = x));
      IF cardinality(bad) > 0 THEN PERFORM ccm.fail('invalid', '{"fields": {"org_ids": "unknown_org"}}'); END IF;
      n.org_ids := orgs;
    END IF;
  END IF;
  BEGIN
    IF _id IS NULL OR _d ? 'starts_at' THEN n.starts_at := coalesce((_d->>'starts_at')::timestamptz, now()); END IF;
    IF _id IS NULL OR _d ? 'ends_at' THEN n.ends_at := (_d->>'ends_at')::timestamptz; END IF;
  EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow OR invalid_text_representation THEN
    PERFORM ccm.fail('invalid', '{"fields": {"starts_at": "invalid"}}');
  END;
  IF n.ends_at IS NOT NULL AND n.ends_at <= n.starts_at THEN PERFORM ccm.fail('invalid', '{"fields": {"ends_at": "invalid"}}'); END IF;
  IF _id IS NULL OR _d ? 'active' THEN
    IF _d ? 'active' AND jsonb_typeof(_d->'active') <> 'boolean' THEN PERFORM ccm.fail('invalid', '{"fields": {"active": "invalid"}}'); END IF;
    n.active := coalesce((_d->>'active')::boolean, true);
  END IF;
  IF _id IS NULL THEN
    INSERT INTO ccm.system_notices(title, body, severity, org_ids, starts_at, ends_at, active, created_by)
    VALUES (n.title, n.body, n.severity, n.org_ids, n.starts_at, n.ends_at, n.active, 'operator:' || op.operator_id::text)
    RETURNING * INTO n;
  ELSE
    UPDATE ccm.system_notices x SET title = n.title, body = n.body, severity = n.severity, org_ids = n.org_ids,
           starts_at = n.starts_at, ends_at = n.ends_at, active = n.active, updated_at = now()
     WHERE x.notice_id = _id RETURNING * INTO n;
  END IF;
  PERFORM ccm.op_log(op, CASE WHEN _id IS NULL THEN 'notice.created' ELSE 'notice.updated' END, NULL, 'notice', n.notice_id::text,
                     jsonb_build_object('severity', n.severity, 'targeted', n.org_ids IS NOT NULL), NULL, _ip);
  RETURN to_jsonb(n);
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_notice_delete(_tok bytea, _id uuid, _ip inet) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, true);
BEGIN
  DELETE FROM ccm.system_notices WHERE notice_id = _id;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  PERFORM ccm.op_log(op, 'notice.deleted', NULL, 'notice', _id::text, '{}'::jsonb, NULL, _ip);
END $f$;

-- Support (Betreiber): lesen alle Betreiberrollen, antworten/schließen operator_admin und operator_support
CREATE OR REPLACE FUNCTION ccm.admin_support(_tok bytea, _status text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); out jsonb;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('id', t.ticket_id, 'org_id', t.org_id, 'org_display_name', o.display_name,
                                               'subject', t.subject, 'status', t.status, 'page', t.page,
                                               'replies', (SELECT count(*) FROM ccm.support_replies r WHERE r.ticket_id = t.ticket_id),
                                               'created_at', t.created_at, 'updated_at', t.updated_at)
                            ORDER BY t.updated_at DESC), '[]'::jsonb) INTO out
    FROM (SELECT * FROM ccm.support_tickets x WHERE _status IS NULL OR x.status = _status ORDER BY x.updated_at DESC LIMIT 500) t
    JOIN ccm.orgs o ON o.org_id = t.org_id;
  PERFORM ccm.op_log(op, 'view.support', NULL, NULL, NULL, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_support_ticket(_tok bytea, _id uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); t ccm.support_tickets; out jsonb;
BEGIN
  SELECT * INTO t FROM ccm.support_tickets x WHERE x.ticket_id = _id;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  out := jsonb_build_object('id', t.ticket_id, 'org_id', t.org_id, 'subject', t.subject, 'message', t.message, 'context', t.context,
                            'page', t.page, 'status', t.status, 'created_at', t.created_at, 'updated_at', t.updated_at,
                            'replies', coalesce((SELECT jsonb_agg(jsonb_build_object('id', r.reply_id, 'author', r.author, 'body', r.body,
                                                                                    'created_at', r.created_at) ORDER BY r.created_at)
                                                   FROM ccm.support_replies r WHERE r.ticket_id = t.ticket_id), '[]'::jsonb));
  PERFORM ccm.op_log(op, 'view.support_ticket', t.org_id, 'support_ticket', _id::text, '{}'::jsonb, NULL, _ip);
  RETURN out;
END $f$;

CREATE OR REPLACE FUNCTION ccm.admin_support_update(_tok bytea, _id uuid, _reply text, _close boolean, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE op ccm.operators := ccm.op_auth(_tok, false); t ccm.support_tickets; b text;
BEGIN
  IF op.role NOT IN ('operator_admin','operator_support') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO t FROM ccm.support_tickets x WHERE x.ticket_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _reply IS NOT NULL THEN
    b := ccm.op_text(_reply, 1, 5000, 'message');
    IF t.status = 'closed' THEN PERFORM ccm.fail('request_closed'); END IF;
    INSERT INTO ccm.support_replies(org_id, ticket_id, author, operator_id, body) VALUES (t.org_id, _id, 'operator', op.operator_id, b);
    UPDATE ccm.support_tickets SET status = 'answered', updated_at = now() WHERE ticket_id = _id;
    PERFORM ccm.op_log(op, 'support.replied', t.org_id, 'support_ticket', _id::text, '{}'::jsonb, '{}'::jsonb, _ip);
  END IF;
  IF _close THEN
    UPDATE ccm.support_tickets SET status = 'closed', closed_at = now(), updated_at = now() WHERE ticket_id = _id;
    PERFORM ccm.op_log(op, 'support.closed', t.org_id, 'support_ticket', _id::text, '{}'::jsonb, '{}'::jsonb, _ip);
  END IF;
  RETURN ccm.admin_support_ticket(_tok, _id, _ip);
END $f$;

-- =====================================================================================================
-- 12 RLS und Rechte
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['custom_roles','org_security','org_retention','onboarding','invoices','org_addons','support_tickets',
                           'support_replies'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
  -- ohne Mandantenbezug: nur Funktionen (Eigentümer)
  FOREACH t IN ARRAY ARRAY['signups','system_notices','worker_heartbeats'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
REVOKE ALL ON ccm.custom_roles, ccm.org_security, ccm.org_retention, ccm.onboarding, ccm.invoices, ccm.org_addons, ccm.support_tickets,
  ccm.support_replies, ccm.signups, ccm.system_notices, ccm.worker_heartbeats, ccm.reserved_slugs, ccm.addons FROM PUBLIC;

GRANT SELECT ON ccm.custom_roles TO ccm_app;                               -- schreiben nur über custom_role_*
GRANT SELECT, INSERT ON ccm.org_security, ccm.org_retention, ccm.onboarding TO ccm_app;
GRANT UPDATE (session_hours, allowed_domains, external_approval, attachment_policy, audit_retention_days, updated_by, updated_at)
  ON ccm.org_security TO ccm_app;
GRANT UPDATE (trash_days, restore_days, mail_years, campaign_years, legal_hold, legal_hold_reason, delete_after, updated_by, updated_at)
  ON ccm.org_retention TO ccm_app;
GRANT UPDATE (steps, later, updated_by, updated_at) ON ccm.onboarding TO ccm_app;
GRANT SELECT ON ccm.invoices, ccm.org_addons TO ccm_app;
GRANT SELECT (addon_id, name, description, active, sort) ON ccm.addons TO ccm_app;
GRANT SELECT, INSERT ON ccm.support_tickets, ccm.support_replies TO ccm_app;
GRANT UPDATE (status, updated_at, closed_at) ON ccm.support_tickets TO ccm_app;
GRANT SELECT ON ccm.org_retention, ccm.org_security TO ccm_worker;

REVOKE ALL ON FUNCTION
  ccm.role_catalogue(), ccm.actor_perms(text, uuid), ccm.actor_has_perm(text, uuid, text), ccm.memberships_role_guard(),
  ccm.role_permissions_guard(), ccm.custom_role_save(text, uuid, uuid, text, text[], text), ccm.custom_role_delete(text, uuid, uuid),
  ccm.custom_role_assign(text, uuid, uuid, uuid), ccm.session_resolve(bytea), ccm.invitations_domain_guard(),
  ccm.attachment_ext_allowed(text, text), ccm.mailbox_purge_due(int), ccm.retention_hold_guard(), ccm.retention_apply(text, boolean),
  ccm.retention_preview(text), ccm.retention_round(int), ccm.signup_slug_check(text), ccm.signup_create(text, text, jsonb, bytea, inet),
  ccm.signup_verify(bytea, bytea, text, inet), ccm.addon_request(text, uuid, text), ccm.addon_request_applied(),
  ccm.invoice_upsert(text, text, text, text, text, date, date, timestamptz, timestamptz, bytea),
  ccm.addon_put(text, jsonb, jsonb, boolean, int, text), ccm.worker_beat(text), ccm.notices_for(text), ccm.saas_housekeeping(),
  ccm.admin_quotas(bytea, inet), ccm.admin_subscriptions(bytea, inet), ccm.admin_domain_overview(bytea, inet),
  ccm.admin_health(bytea, inet), ccm.admin_notices(bytea, inet), ccm.admin_notice_put(bytea, uuid, jsonb, inet),
  ccm.admin_notice_delete(bytea, uuid, inet), ccm.admin_support(bytea, text, inet), ccm.admin_support_ticket(bytea, uuid, inet),
  ccm.admin_support_update(bytea, uuid, text, boolean, inet)
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  ccm.role_catalogue(), ccm.session_resolve(bytea), ccm.custom_role_save(text, uuid, uuid, text, text[], text),
  ccm.custom_role_delete(text, uuid, uuid), ccm.custom_role_assign(text, uuid, uuid, uuid), ccm.attachment_ext_allowed(text, text),
  ccm.retention_preview(text), ccm.signup_slug_check(text), ccm.signup_create(text, text, jsonb, bytea, inet),
  ccm.signup_verify(bytea, bytea, text, inet), ccm.addon_request(text, uuid, text), ccm.notices_for(text),
  ccm.admin_quotas(bytea, inet), ccm.admin_subscriptions(bytea, inet), ccm.admin_domain_overview(bytea, inet),
  ccm.admin_health(bytea, inet), ccm.admin_notices(bytea, inet), ccm.admin_notice_put(bytea, uuid, jsonb, inet),
  ccm.admin_notice_delete(bytea, uuid, inet), ccm.admin_support(bytea, text, inet), ccm.admin_support_ticket(bytea, uuid, inet),
  ccm.admin_support_update(bytea, uuid, text, boolean, inet)
TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.mailbox_purge_due(int), ccm.retention_round(int), ccm.worker_beat(text), ccm.saas_housekeeping()
TO ccm_worker;
RESET ROLE;
