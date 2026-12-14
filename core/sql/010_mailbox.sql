-- Strang Postfach: Papierkorb (Unterhaltungen und Nachrichten), eigene Ordner, Signaturen, Vorlagen, Suche, Weiterleiten.
-- Bestehende Tabellen werden nur ergänzt (Spalten, CHECK, Trigger); Löschen endgültig nur über SECURITY DEFINER-Funktionen.

-- Trigramm-Index für die Suche (optional): Erweiterung nur als Superuser, daher vor SET ROLE. Fehlt pg_trgm, läuft die
-- Suche ohne Index weiter (ILIKE).
DO $$
BEGIN
  CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public;
EXCEPTION WHEN OTHERS THEN
  RAISE NOTICE 'pg_trgm nicht verfügbar: Suche ohne Trigramm-Index';
END $$;

SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Eigene Ordner je Mandant (Label-Semantik: eine Unterhaltung bleibt in ihrem Systemordner inbox/archive und kann
-- zusätzlich genau einem eigenen Ordner zugeordnet sein)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.mail_folders (
  folder_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60 AND name !~ '[\r\n<>]'),
  color text CHECK (color ~ '^#[0-9a-fA-F]{6}$'),
  position int NOT NULL DEFAULT 0 CHECK (position BETWEEN 0 AND 1000),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, folder_id));
CREATE UNIQUE INDEX IF NOT EXISTS mail_folders_name ON ccm.mail_folders(org_id, lower(btrim(name)));

-- =====================================================================================================
-- Unterhaltungen: Papierkorb und eigener Ordner
-- =====================================================================================================
ALTER TABLE ccm.conversations DROP CONSTRAINT IF EXISTS conversations_folder_check;
ALTER TABLE ccm.conversations ADD CONSTRAINT conversations_folder_check CHECK (folder IN ('inbox','archive','spam','trash'));
ALTER TABLE ccm.conversations ADD COLUMN IF NOT EXISTS trashed_at timestamptz;
ALTER TABLE ccm.conversations ADD COLUMN IF NOT EXISTS restore_folder text;     -- Ordner vor dem Papierkorb
ALTER TABLE ccm.conversations ADD COLUMN IF NOT EXISTS custom_folder_id uuid;
ALTER TABLE ccm.conversations DROP CONSTRAINT IF EXISTS conversations_restore_folder_check;
ALTER TABLE ccm.conversations ADD CONSTRAINT conversations_restore_folder_check CHECK (restore_folder IN ('inbox','archive','spam'));
ALTER TABLE ccm.conversations DROP CONSTRAINT IF EXISTS conversations_trash_consistent;
ALTER TABLE ccm.conversations ADD CONSTRAINT conversations_trash_consistent CHECK ((folder = 'trash') = (trashed_at IS NOT NULL));
-- Zusammengesetzter Fremdschlüssel: ein Ordner eines anderen Mandanten ist nie zuordenbar. Löschen des Ordners leert nur die Zuordnung.
ALTER TABLE ccm.conversations DROP CONSTRAINT IF EXISTS conversations_custom_folder_fk;
ALTER TABLE ccm.conversations ADD CONSTRAINT conversations_custom_folder_fk FOREIGN KEY (org_id, custom_folder_id)
  REFERENCES ccm.mail_folders(org_id, folder_id) ON DELETE SET NULL (custom_folder_id);
CREATE INDEX IF NOT EXISTS conversations_custom ON ccm.conversations(org_id, custom_folder_id, last_message_at DESC)
  WHERE custom_folder_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS conversations_trash_due ON ccm.conversations(trashed_at) WHERE folder = 'trash';

-- trashed_at/restore_folder pflegt der Trigger (API und Worker setzen nur folder). Kommt eine neue Mail in eine Unterhaltung
-- im Papierkorb (Worker erhöht message_count), wandert sie zurück in den Posteingang bzw. Spam.
CREATE OR REPLACE FUNCTION ccm.mailbox_conv_folder() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF OLD.folder = 'trash' AND NEW.folder = 'trash' AND NEW.message_count > OLD.message_count THEN
    NEW.folder := CASE WHEN OLD.restore_folder = 'spam' THEN 'spam' ELSE 'inbox' END;
  END IF;
  IF NEW.folder = 'trash' AND OLD.folder <> 'trash' THEN
    NEW.trashed_at := now();
    NEW.restore_folder := OLD.folder;
  ELSIF NEW.folder <> 'trash' THEN
    NEW.trashed_at := NULL;
    NEW.restore_folder := NULL;
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS mailbox_conv_folder ON ccm.conversations;
CREATE TRIGGER mailbox_conv_folder BEFORE UPDATE OF folder, message_count ON ccm.conversations
  FOR EACH ROW EXECUTE FUNCTION ccm.mailbox_conv_folder();

-- =====================================================================================================
-- Nachrichten (Entwürfe, Gesendete): sichtbarer Ordner für die Oberfläche. `state` bleibt unberührt.
-- =====================================================================================================
ALTER TABLE ccm.messages ADD COLUMN IF NOT EXISTS mailbox_folder text NOT NULL DEFAULT 'main';
ALTER TABLE ccm.messages ADD COLUMN IF NOT EXISTS trashed_at timestamptz;
ALTER TABLE ccm.messages DROP CONSTRAINT IF EXISTS messages_mailbox_folder_check;
ALTER TABLE ccm.messages ADD CONSTRAINT messages_mailbox_folder_check CHECK (mailbox_folder IN ('main','trash'));
ALTER TABLE ccm.messages DROP CONSTRAINT IF EXISTS messages_trash_consistent;
ALTER TABLE ccm.messages ADD CONSTRAINT messages_trash_consistent CHECK ((mailbox_folder = 'trash') = (trashed_at IS NOT NULL));
CREATE INDEX IF NOT EXISTS messages_trash_due ON ccm.messages(trashed_at) WHERE mailbox_folder = 'trash';

-- Ein Entwurf im Papierkorb wird nicht versendet (zweite Sperre neben der API; greift auch in ccm.enqueue_message).
CREATE OR REPLACE FUNCTION ccm.mailbox_msg_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF OLD.state = 'draft' AND NEW.state <> 'draft' AND OLD.mailbox_folder = 'trash' THEN
    RAISE EXCEPTION 'ccm:send_blocked' USING DETAIL = '{"blockers":[{"code":"message_in_trash","count":0,"sample":[]}]}';
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS mailbox_msg_guard ON ccm.messages;
CREATE TRIGGER mailbox_msg_guard BEFORE UPDATE OF state ON ccm.messages
  FOR EACH ROW EXECUTE FUNCTION ccm.mailbox_msg_guard();

-- =====================================================================================================
-- Signaturen: je Benutzer mehrere (eine Standard), optional eine Organisationssignatur als Standard (user_id NULL)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.signatures (
  signature_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid REFERENCES ccm.users(user_id),          -- NULL = Organisation
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80 AND name !~ '[\r\n]'),
  body_html text NOT NULL CHECK (length(body_html) <= 5000),   -- bereinigt (content.clean_html)
  is_default boolean NOT NULL DEFAULT false,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS signatures_user_default ON ccm.signatures(org_id, user_id) WHERE is_default AND user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS signatures_org_default ON ccm.signatures(org_id) WHERE is_default AND user_id IS NULL;
CREATE INDEX IF NOT EXISTS signatures_owner ON ccm.signatures(org_id, user_id);

-- =====================================================================================================
-- Vorlagen: kind 'regular' (Strang Postfach) und 'newsletter' (Strang Kampagnen); org-weit oder persönlich
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.mail_templates (
  template_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL DEFAULT 'regular' CHECK (kind IN ('regular','newsletter')),
  scope text NOT NULL CHECK (scope IN ('org','personal')),
  owner_user_id uuid REFERENCES ccm.users(user_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 120 AND name !~ '[\r\n]'),
  subject text NOT NULL DEFAULT '' CHECK (length(subject) <= 250 AND subject !~ '[\r\n]'),
  body_html text NOT NULL DEFAULT '' CHECK (length(body_html) <= 200000),   -- bereinigt
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((scope = 'personal') = (owner_user_id IS NOT NULL)));
CREATE INDEX IF NOT EXISTS mail_templates_list ON ccm.mail_templates(org_id, kind, lower(name));

-- =====================================================================================================
-- Row-Level-Security
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['mail_folders','signatures','mail_templates'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- =====================================================================================================
-- Suche: Trigramm-Indizes, nur wenn pg_trgm vorhanden ist
-- =====================================================================================================
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
    EXECUTE 'CREATE INDEX IF NOT EXISTS conversations_search_trgm ON ccm.conversations '
            'USING gin ((subject || '' '' || last_from || '' '' || snippet) public.gin_trgm_ops)';
    EXECUTE 'CREATE INDEX IF NOT EXISTS messages_subject_trgm ON ccm.messages USING gin (subject public.gin_trgm_ops)';
  END IF;
END $$;

-- =====================================================================================================
-- Anhänge weiterleiten: Kopie einer sauber geprüften Datei als neuer ausgehender Anhang.
-- Gleiche Bytes (sha256 identisch), daher bleibt der Prüfstatus 'clean'; nicht saubere Dateien werden nie kopiert.
-- Dateityp-Prüfung (Endung/Magic wie beim Hochladen) macht die API vor dem Aufruf.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mailbox_copy_attachment(_org text, _user uuid, _src uuid, _content_type text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.attachments; nid uuid;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.attachments WHERE attachment_id = _src AND org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF a.scan_status <> 'clean' OR public.digest(a.data, 'sha256') <> a.sha256 THEN RETURN NULL; END IF;
  INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, scan_status, scan_detail,
                              scanned_at, data)
  VALUES (_org, 'out', _user, a.filename, left(coalesce(_content_type, a.content_type), 100), a.size, a.sha256, 'clean',
          'copy_of_clean', a.scanned_at, a.data)
  RETURNING attachment_id INTO nid;
  RETURN nid;
END $f$;

-- =====================================================================================================
-- Endgültig löschen (nur aus dem Papierkorb). Interne Funktionen ohne Rechte für API/Worker.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mailbox_drop_conversation(_org text, _cid uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE atts uuid[];
BEGIN
  PERFORM 1 FROM ccm.conversations WHERE conversation_id = _cid AND org_id = _org AND folder = 'trash' FOR UPDATE;
  IF NOT FOUND THEN RETURN false; END IF;
  atts := ARRAY(SELECT ia.attachment_id FROM ccm.inbound_attachments ia JOIN ccm.inbound_messages i USING (inbound_id)
                 WHERE i.conversation_id = _cid AND i.org_id = _org);
  DELETE FROM ccm.inbound_attachments ia USING ccm.inbound_messages i
   WHERE ia.inbound_id = i.inbound_id AND i.conversation_id = _cid AND i.org_id = _org;
  DELETE FROM ccm.attachments a WHERE a.attachment_id = ANY (atts) AND a.org_id = _org AND a.direction = 'in'
     AND NOT EXISTS (SELECT 1 FROM ccm.inbound_attachments x WHERE x.attachment_id = a.attachment_id)
     AND NOT EXISTS (SELECT 1 FROM ccm.message_attachments x WHERE x.attachment_id = a.attachment_id);
  DELETE FROM ccm.inbound_messages WHERE conversation_id = _cid AND org_id = _org;
  -- Gesendete Antworten bleiben unter „Gesendet“, verlieren nur die Zuordnung
  UPDATE ccm.messages SET conversation_id = NULL WHERE conversation_id = _cid AND org_id = _org;
  DELETE FROM ccm.conversations WHERE conversation_id = _cid AND org_id = _org;
  RETURN true;
END $f$;

CREATE OR REPLACE FUNCTION ccm.mailbox_drop_message(_org text, _mid uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE atts uuid[];
BEGIN
  PERFORM 1 FROM ccm.messages WHERE message_id = _mid AND org_id = _org AND mailbox_folder = 'trash'
     AND state IN ('draft','sent','partially_failed','failed','cancelled') FOR UPDATE;
  IF NOT FOUND THEN RETURN false; END IF;
  atts := ARRAY(SELECT attachment_id FROM ccm.message_attachments WHERE message_id = _mid);
  DELETE FROM ccm.message_attachments WHERE message_id = _mid;
  -- Zustellereignisse enthalten Adressen: mit löschen. Verbrauch (usage_ledger) bleibt als Zahl erhalten.
  DELETE FROM ccm.delivery_events e USING ccm.send_jobs j
   WHERE j.message_id = _mid AND j.provider_email_id IS NOT NULL AND e.provider_email_id = j.provider_email_id;
  DELETE FROM ccm.message_recipients WHERE message_id = _mid;
  DELETE FROM ccm.send_jobs WHERE message_id = _mid;
  DELETE FROM ccm.messages WHERE message_id = _mid AND org_id = _org;
  DELETE FROM ccm.attachments a WHERE a.attachment_id = ANY (atts) AND a.org_id = _org AND a.direction = 'out'
     AND NOT EXISTS (SELECT 1 FROM ccm.message_attachments x WHERE x.attachment_id = a.attachment_id);
  RETURN true;
END $f$;

-- API: endgültig löschen. -> 'deleted' | 'not_in_trash' | 'in_use' (anderer Strang verweist noch auf die Nachricht)
CREATE OR REPLACE FUNCTION ccm.mailbox_delete(_org text, _user uuid, _kind text, _id uuid, _ip inet) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ok boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  -- Recht nochmals im Datenbankkern prüfen
  IF NOT EXISTS (SELECT 1 FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
                   JOIN ccm.role_permissions p ON p.role = mm.role AND p.permission = 'mailbox.delete'
                  WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active') THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  IF _kind NOT IN ('conversation','message') THEN PERFORM ccm.fail('invalid'); END IF;
  BEGIN
    IF _kind = 'conversation' THEN ok := ccm.mailbox_drop_conversation(_org, _id);
    ELSE ok := ccm.mailbox_drop_message(_org, _id); END IF;
  EXCEPTION WHEN foreign_key_violation THEN
    RETURN 'in_use';
  END;
  IF NOT ok THEN RETURN 'not_in_trash'; END IF;
  PERFORM ccm.log(_org, _user, NULL, 'mailbox.deleted', _kind, _id::text, '{}'::jsonb, _ip);
  RETURN 'deleted';
END $f$;

-- Worker: alles, was länger als 30 Tage im Papierkorb liegt, über alle Mandanten endgültig löschen. -> Anzahl
CREATE OR REPLACE FUNCTION ccm.mailbox_purge_due(_limit int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r record; n int := 0; ok boolean;
BEGIN
  FOR r IN
    SELECT * FROM (
      SELECT 'conversation'::text AS kind, c.org_id, c.conversation_id AS id, c.trashed_at FROM ccm.conversations c
       WHERE c.folder = 'trash' AND c.trashed_at < now() - interval '30 days'
      UNION ALL
      SELECT 'message', m.org_id, m.message_id, m.trashed_at FROM ccm.messages m
       WHERE m.mailbox_folder = 'trash' AND m.trashed_at < now() - interval '30 days'
         AND m.state IN ('draft','sent','partially_failed','failed','cancelled')) x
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

REVOKE ALL ON FUNCTION ccm.mailbox_conv_folder(), ccm.mailbox_msg_guard(),
  ccm.mailbox_copy_attachment(text, uuid, uuid, text), ccm.mailbox_drop_conversation(text, uuid),
  ccm.mailbox_drop_message(text, uuid), ccm.mailbox_delete(text, uuid, text, uuid, inet), ccm.mailbox_purge_due(int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.mailbox_copy_attachment(text, uuid, uuid, text), ccm.mailbox_delete(text, uuid, text, uuid, inet)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.mailbox_purge_due(int) TO ccm_worker;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner', ARRAY['templates.manage_org','signatures.manage_org','mailbox.delete']),
  ('admin', ARRAY['templates.manage_org','signatures.manage_org','mailbox.delete'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.mail_folders, ccm.signatures, ccm.mail_templates TO ccm_app;
GRANT UPDATE (custom_folder_id) ON ccm.conversations TO ccm_app;     -- trashed_at/restore_folder setzt der Trigger
GRANT UPDATE (mailbox_folder, trashed_at) ON ccm.messages TO ccm_app;
RESET ROLE;
