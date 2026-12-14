-- Strang Nachrichten-Extras (Org-Mail über Resend): Versandart eines Entwurfs wechseln, Nachrichtenoptionen (Priorität,
-- geplanter Versand, Absenderidentität), Vertretung (Delegation), Rückruf („Senden rückgängig“), Einladungen (ICS),
-- Kontaktnotizen. Nur additiv; bestehende Funktionen bleiben unverändert (ccm.enqueue_message wird nur umhüllt).
--
-- Versand mit Extras: ccm.msgx_enqueue ruft ccm.enqueue_message bzw. ccm.enqueue_message_at in derselben Transaktion auf
-- (alle Limits, Idempotenz, Klassifizierung, Reservierung unverändert) und setzt danach not_before = now() + Rückrufzeit.
-- Rückruf (ccm.msgx_recall): nur solange kein Job vergeben wurde (claim_jobs sperrt mit SKIP LOCKED; der Rückruf sperrt die
-- Jobs mit FOR UPDATE und sieht danach den wahren Stand). Reservierung wird freigegeben, Jobs/Empfängerzeilen entfernt,
-- die Nachricht ist wieder Entwurf (neue Version: eine verspätete Wiederholung des alten Sendeaufrufs scheitert an der Version).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
-- Rückrufzeit je Organisation (fehlt die Zeile: 10 s)
CREATE TABLE IF NOT EXISTS ccm.sending_policies (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  undo_seconds int NOT NULL DEFAULT 10 CHECK (undo_seconds IN (0, 5, 10, 20, 30)),
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now());

-- Optionen je Nachricht. identity_id: sender_id einer Organisationsidentität ODER user_id (persönliche Identität).
CREATE TABLE IF NOT EXISTS ccm.message_options (
  message_id uuid PRIMARY KEY REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  priority text NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high')),
  send_at timestamptz,
  identity_id uuid,
  undo_until timestamptz,               -- nur ccm.msgx_enqueue/ccm.msgx_recall
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS message_options_org ON ccm.message_options(org_id);

-- Vertretung: delegate_user darf (je nach mode) als Identität senden. scope 'org': Organisationsidentität (sender_id),
-- nur owner/admin legen an. scope 'personal': persönliche Identität des grantor_user (seine Adresse auf einer verifizierten
-- Absenderdomain der Organisation). mode 'read' ist gespeichert, gewährt in diesem Strang aber keine Absenderidentität.
CREATE TABLE IF NOT EXISTS ccm.delegations (
  delegation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  grantor_user uuid NOT NULL REFERENCES ccm.users(user_id),
  delegate_user uuid NOT NULL REFERENCES ccm.users(user_id),
  mode text NOT NULL CHECK (mode IN ('read','send_as','on_behalf')),
  scope text NOT NULL CHECK (scope IN ('org','personal')),
  sender_id uuid REFERENCES ccm.sender_identities(sender_id) ON DELETE CASCADE,
  created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (grantor_user <> delegate_user),
  CHECK ((scope = 'org') = (sender_id IS NOT NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS delegations_target
  ON ccm.delegations(org_id, delegate_user, scope, (coalesce(sender_id, grantor_user)));
CREATE INDEX IF NOT EXISTS delegations_grantor ON ccm.delegations(org_id, grantor_user);

-- Einladung (ICS) je Nachricht: gespeicherte Angaben + Anhang (text/calendar; method=REQUEST). UID bleibt bei Ersatz gleich,
-- SEQUENCE steigt (Kalender aktualisieren den Termin statt einen zweiten anzulegen).
CREATE TABLE IF NOT EXISTS ccm.message_invites (
  message_id uuid PRIMARY KEY REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  attachment_id uuid NOT NULL REFERENCES ccm.attachments(attachment_id) ON DELETE CASCADE,
  uid text NOT NULL CHECK (uid ~ '^[A-Za-z0-9@._-]{1,200}$'),
  sequence int NOT NULL DEFAULT 0 CHECK (sequence >= 0),
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  starts_at timestamptz NOT NULL,
  ends_at timestamptz NOT NULL,
  timezone text CHECK (length(timezone) <= 64 AND timezone ~ '^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$'),
  location text CHECK (length(location) <= 300),
  description text CHECK (length(description) <= 5000),
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at > starts_at AND ends_at <= starts_at + interval '31 days'));

-- Interne Notizen zu Kontakten (reiner Text, nie in Mails)
CREATE TABLE IF NOT EXISTS ccm.contact_notes (
  note_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  author_user uuid NOT NULL,
  body text NOT NULL CHECK (length(btrim(body)) BETWEEN 1 AND 5000),
  created_at timestamptz NOT NULL DEFAULT now(),
  edited_at timestamptz);
CREATE INDEX IF NOT EXISTS contact_notes_contact ON ccm.contact_notes(contact_id, created_at DESC, note_id DESC);

-- =====================================================================================================
-- Row-Level-Security und Rechte
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['sending_policies','message_options','delegations','message_invites','contact_notes'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

GRANT SELECT, INSERT ON ccm.sending_policies TO ccm_app;
GRANT UPDATE (undo_seconds, updated_by, updated_at) ON ccm.sending_policies TO ccm_app;
GRANT SELECT, INSERT ON ccm.message_options TO ccm_app;
GRANT UPDATE (priority, send_at, identity_id, updated_by, updated_at) ON ccm.message_options TO ccm_app;   -- undo_until nur Funktionen
GRANT SELECT ON ccm.message_options, ccm.message_invites TO ccm_app, ccm_worker;
GRANT SELECT, INSERT, DELETE ON ccm.contact_notes TO ccm_app;
GRANT UPDATE (body, edited_at) ON ccm.contact_notes TO ccm_app;
-- delegations: nur über Funktionen (Rechteprüfung im Datenbankkern)

-- =====================================================================================================
-- Hilfen: Rolle und Recht eines aktiven Mitglieds
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_role(_org text, _user uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT mm.role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active' $f$;

CREATE OR REPLACE FUNCTION ccm.msgx_can(_org text, _user uuid, _perm text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = ccm.msgx_role(_org, _user) AND p.permission = _perm) $f$;

-- Persönliche Identität: Adresse des Benutzers, wenn ihre Domain eine verifizierte Absenderdomain (mit Schlüssel) der
-- Organisation ist. Versand über den Schlüssel dieser Domain (sender_id = Träger).
CREATE OR REPLACE FUNCTION ccm.msgx_personal_identity(_org text, _user uuid)
RETURNS TABLE(sender_id uuid, email text, display_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT s.sender_id, u.email_norm,
         coalesce(nullif(btrim(regexp_replace(left(u.display_name, 80), '[\r\n<>"]', '', 'g')), ''), split_part(u.email_norm, '@', 1))
    FROM ccm.users u
    JOIN ccm.memberships mm ON mm.user_id = u.user_id AND mm.org_id = _org AND mm.status = 'active'
    JOIN ccm.sender_identities s ON s.org_id = _org AND s.domain = split_part(u.email_norm, '@', 2)
   WHERE u.user_id = _user AND u.status = 'active'
     AND u.email_norm ~ '^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$'
     AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
   ORDER BY s.is_default DESC, s.created_at LIMIT 1 $f$;

-- Identitäten, als die _user senden darf (nur mit messages.send):
--   Standardabsender der Organisation (alle), weitere Organisationsidentitäten (owner/admin), eigene persönliche Identität,
--   per Vertretung (send_as/on_behalf) freigegebene Organisations- und persönliche Identitäten.
-- on_behalf nur, wenn der Vertreter selbst eine gültige Adresse hat (Sender-Kopfzeile).
CREATE OR REPLACE FUNCTION ccm.msgx_identities(_org text, _user uuid)
RETURNS TABLE(identity_id uuid, kind text, email text, display_name text, mode text, sender_id uuid, grantor_id uuid, is_default boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  WITH me AS (
    SELECT mm.role, u.email_norm AS my_email FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
     WHERE ccm.org_guard(_org) AND mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active'
       AND EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = mm.role AND p.permission = 'messages.send')),
  ok AS (SELECT s.* FROM ccm.sender_identities s
          WHERE s.org_id = _org AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL),
  c AS (
    SELECT ok.sender_id AS iid, 'org'::text AS k, ok.from_email AS em, ok.from_name AS dn, 'own'::text AS md, ok.sender_id AS sid,
           NULL::uuid AS gr, ok.is_default AS isdef, 0 AS rk
      FROM ok, me WHERE ok.is_default OR me.role IN ('owner','admin')
    UNION ALL
    SELECT ok.sender_id, 'org', ok.from_email, ok.from_name, d.mode, ok.sender_id, d.grantor_user, ok.is_default,
           CASE d.mode WHEN 'send_as' THEN 1 ELSE 2 END
      FROM me, ccm.delegations d JOIN ok ON ok.sender_id = d.sender_id
     WHERE d.org_id = _org AND d.delegate_user = _user AND d.scope = 'org' AND d.mode IN ('send_as','on_behalf')
       AND (d.mode = 'send_as' OR coalesce(me.my_email, '') ~ '^[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+$')
    UNION ALL
    SELECT _user, 'personal', p.email, p.display_name, 'own', p.sender_id, NULL::uuid, false, 0
      FROM me, ccm.msgx_personal_identity(_org, _user) p
    UNION ALL
    SELECT d.grantor_user, 'personal', p.email, p.display_name, d.mode, p.sender_id, d.grantor_user, false,
           CASE d.mode WHEN 'send_as' THEN 1 ELSE 2 END
      FROM me, ccm.delegations d, LATERAL ccm.msgx_personal_identity(_org, d.grantor_user) p
     WHERE d.org_id = _org AND d.delegate_user = _user AND d.scope = 'personal' AND d.mode IN ('send_as','on_behalf')
       AND (d.mode = 'send_as' OR coalesce(me.my_email, '') ~ '^[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+$'))
  SELECT x.iid, x.k, x.em, x.dn, x.md, x.sid, x.gr, x.isdef
    FROM (SELECT DISTINCT ON (c.iid) c.* FROM c ORDER BY c.iid, c.rk) x
   ORDER BY x.isdef DESC, x.k, x.em $f$;

-- =====================================================================================================
-- Versandart eines Entwurfs wechseln (Felder bereitet die API vor; hier Rechte, Zustand, Version atomar)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_set_mode(_org text, _user uuid, _message uuid, _version int, _mode text,
                                             _to jsonb, _cc jsonb, _bcc jsonb, _contact_ids uuid[], _tags text[],
                                             _subject text, _body text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; v int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _mode NOT IN ('conversation','individual') THEN PERFORM ccm.fail('invalid', '{"fields":{"mode":"invalid"}}'); END IF;
  IF NOT ccm.msgx_can(_org, _user, 'messages.write')
     OR (_mode = 'individual' AND NOT ccm.msgx_can(_org, _user, 'messages.send_individual')) THEN
    PERFORM ccm.fail('forbidden');
  END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message AND mailbox_folder <> 'deleted' FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.state <> 'draft' THEN PERFORM ccm.fail('not_a_draft'); END IF;
  IF m.version <> _version THEN PERFORM ccm.fail('version_conflict'); END IF;
  IF _mode = 'individual' AND (m.conversation_id IS NOT NULL OR m.in_reply_to IS NOT NULL) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"mode":"reply_requires_conversation"}}');
  END IF;
  UPDATE ccm.messages SET mode = _mode, to_addrs = coalesce(_to, '[]'), cc_addrs = coalesce(_cc, '[]'), bcc_addrs = coalesce(_bcc, '[]'),
         recipient_contact_ids = coalesce(_contact_ids, '{}'), recipient_tags = coalesce(_tags, '{}'),
         subject = coalesce(_subject, subject), body_html = coalesce(_body, body_html),
         declaration_regular = false, declared_by = NULL, declared_at = NULL,
         version = version + 1, updated_at = now()
   WHERE message_id = _message RETURNING version INTO v;
  RETURN v;
END $f$;

-- =====================================================================================================
-- Versand mit Extras: Identität vorab prüfen, geplanter Versand aus den Optionen, Rückrufzeit
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_enqueue(_org text, _user uuid, _message uuid, _idem uuid, _version int,
                                            _count int, _classification text, _fingerprint bytea, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; o ccm.message_options; r jsonb; undo int; scheduled boolean := false; until timestamptz;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO o FROM ccm.message_options WHERE org_id = _org AND message_id = _message;
  IF m.state = 'draft' THEN
    IF o.identity_id IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM ccm.msgx_identities(_org, _user) x WHERE x.identity_id = o.identity_id) THEN
      PERFORM ccm.fail('forbidden', '{"code":"identity_not_allowed"}');
    END IF;
    IF o.send_at IS NOT NULL AND o.send_at <= now() THEN
      PERFORM ccm.fail('invalid', '{"fields":{"send_at":"past"}}');
    END IF;
  END IF;
  scheduled := o.send_at IS NOT NULL;
  IF scheduled THEN
    r := ccm.enqueue_message_at(_org, _user, _message, _idem, _version, _count, _classification, _fingerprint, _ip, o.send_at);
  ELSE
    r := ccm.enqueue_message(_org, _user, _message, _idem, _version, _count, _classification, _fingerprint, _ip);
  END IF;
  IF (r->>'replay')::boolean THEN
    RETURN r || jsonb_build_object('undo_until', o.undo_until, 'scheduled_for', o.send_at);
  END IF;
  SELECT coalesce((SELECT p.undo_seconds FROM ccm.sending_policies p WHERE p.org_id = _org), 10) INTO undo;
  IF NOT scheduled AND undo > 0 THEN
    until := now() + make_interval(secs => undo);
    UPDATE ccm.send_jobs SET not_before = until, next_attempt_at = until
     WHERE org_id = _org AND message_id = _message AND status = 'queued';
  END IF;
  INSERT INTO ccm.message_options(message_id, org_id, undo_until, updated_by)
  VALUES (_message, _org, until, _user)
  ON CONFLICT (message_id) DO UPDATE SET undo_until = EXCLUDED.undo_until, updated_at = now();
  PERFORM ccm.log(_org, _user, NULL, 'message.send_extras', 'message', _message::text,
                  jsonb_build_object('undo_seconds', CASE WHEN scheduled THEN 0 ELSE undo END, 'scheduled', scheduled,
                                     'priority', coalesce(o.priority, 'normal'), 'identity', o.identity_id IS NOT NULL), _ip);
  RETURN r || jsonb_build_object('undo_until', until, 'undo_seconds', CASE WHEN scheduled THEN 0 ELSE undo END,
                                 'scheduled_for', o.send_at);
END $f$;

-- =====================================================================================================
-- Rückruf / Planung aufheben: zurück zum Entwurf, solange kein Job vergeben ist; sonst too_late
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_recall(_org text, _user uuid, _message uuid, _unschedule boolean, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; role text; n int := 0; released int := 0; j record; was_scheduled boolean;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  role := ccm.msgx_role(_org, _user);
  IF role IS NULL OR NOT ccm.msgx_can(_org, _user, 'messages.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message AND mailbox_folder <> 'deleted' FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  -- Nur wer eingereiht hat, oder owner/admin
  IF m.queued_by IS DISTINCT FROM _user AND role NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF m.state = 'draft' THEN PERFORM ccm.fail('not_queued'); END IF;
  IF m.state <> 'queued' THEN PERFORM ccm.fail('too_late', jsonb_build_object('state', m.state)); END IF;
  -- Jobs sperren: läuft gerade eine Vergabe, warten wir auf sie und sehen danach 'sending'
  PERFORM 1 FROM ccm.send_jobs WHERE org_id = _org AND message_id = _message FOR UPDATE;
  IF EXISTS (SELECT 1 FROM ccm.send_jobs WHERE org_id = _org AND message_id = _message
              AND (status NOT IN ('queued','suppressed') OR attempts > 0)) THEN
    PERFORM ccm.fail('too_late', '{"state":"sending"}');
  END IF;
  was_scheduled := EXISTS (SELECT 1 FROM ccm.send_jobs WHERE message_id = _message AND not_before IS NOT NULL
                            AND not_before > coalesce((SELECT o.undo_until FROM ccm.message_options o WHERE o.message_id = _message), '-infinity'));
  FOR j IN SELECT job_id FROM ccm.send_jobs WHERE org_id = _org AND message_id = _message LOOP
    n := n + 1;
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id, message_id)
    SELECT _org, 'email_released', -u.quantity, u.job_id, _message FROM ccm.usage_ledger u
     WHERE u.job_id = j.job_id AND u.kind = 'email_reserved'
    ON CONFLICT DO NOTHING;
    IF FOUND THEN released := released + 1; END IF;
  END LOOP;
  DELETE FROM ccm.message_recipients WHERE org_id = _org AND message_id = _message;
  DELETE FROM ccm.send_jobs WHERE org_id = _org AND message_id = _message;
  UPDATE ccm.messages SET state = 'draft', idempotency_key = NULL, idempotency_fingerprint = NULL, sender_id = NULL,
         queued_by = NULL, queued_at = NULL, version = version + 1, updated_at = now()
   WHERE message_id = _message;
  UPDATE ccm.message_options SET undo_until = NULL, send_at = CASE WHEN _unschedule THEN NULL ELSE send_at END, updated_at = now()
   WHERE message_id = _message;
  PERFORM ccm.log(_org, _user, NULL, CASE WHEN _unschedule THEN 'message.unscheduled' ELSE 'message.recalled' END,
                  'message', _message::text, jsonb_build_object('jobs', n, 'released', released, 'scheduled', was_scheduled), _ip);
  RETURN jsonb_build_object('state', 'draft', 'version', m.version + 1, 'jobs', n, 'released', released);
END $f$;

-- =====================================================================================================
-- Einladung (ICS-Anhang) setzen/entfernen. Inhalt erzeugt die API (core/ccm/w_msgextras.py: invite_ics).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_invite_set(_org text, _user uuid, _message uuid, _data bytea, _uid text, _meta jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; old ccm.message_invites; aid uuid; pos int; seq int := 0;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.msgx_can(_org, _user, 'messages.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message AND mailbox_folder <> 'deleted' FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.state <> 'draft' THEN PERFORM ccm.fail('not_a_draft'); END IF;
  IF _data IS NULL OR octet_length(_data) = 0 OR octet_length(_data) > 65536 THEN PERFORM ccm.fail('invalid'); END IF;
  SELECT * INTO old FROM ccm.message_invites WHERE message_id = _message;
  IF FOUND THEN
    seq := old.sequence + 1;
    SELECT ma.position INTO pos FROM ccm.message_attachments ma WHERE ma.message_id = _message AND ma.attachment_id = old.attachment_id;
    DELETE FROM ccm.message_invites WHERE message_id = _message;
    DELETE FROM ccm.attachments WHERE attachment_id = old.attachment_id;   -- Verknüpfung entfällt per CASCADE
  END IF;
  IF (SELECT count(*) FROM ccm.message_attachments WHERE message_id = _message) >= 10 THEN
    PERFORM ccm.fail('invalid', '{"fields":{"attachment_ids":"too_many"}}');
  END IF;
  -- vom Server erzeugter Text (kein Upload): ohne Virenprüfung als geprüft markiert
  INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, scan_status, scan_detail, scanned_at, data)
  VALUES (_org, 'out', _user, 'invite.ics', 'text/calendar; method=REQUEST; charset=UTF-8', octet_length(_data),
          public.digest(_data, 'sha256'), 'clean', 'server_generated', now(), _data)
  RETURNING attachment_id INTO aid;
  INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position)
  VALUES (_org, _message, aid, coalesce(pos, (SELECT coalesce(max(position) + 1, 0) FROM ccm.message_attachments WHERE message_id = _message)));
  INSERT INTO ccm.message_invites(message_id, org_id, attachment_id, uid, sequence, title, starts_at, ends_at, timezone, location,
                                  description, updated_by)
  VALUES (_message, _org, aid, coalesce(old.uid, _uid), seq, _meta->>'title', (_meta->>'starts_at')::timestamptz,
          (_meta->>'ends_at')::timestamptz, nullif(_meta->>'timezone', ''), nullif(_meta->>'location', ''),
          nullif(_meta->>'description', ''), _user);
  UPDATE ccm.messages SET version = version + 1, updated_at = now() WHERE message_id = _message;
  PERFORM ccm.log(_org, _user, NULL, 'message.invite_set', 'message', _message::text, jsonb_build_object('sequence', seq), NULL);
  RETURN jsonb_build_object('attachment_id', aid, 'uid', coalesce(old.uid, _uid), 'sequence', seq);
END $f$;

CREATE OR REPLACE FUNCTION ccm.msgx_invite_remove(_org text, _user uuid, _message uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; old ccm.message_invites;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.msgx_can(_org, _user, 'messages.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message AND mailbox_folder <> 'deleted' FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.state <> 'draft' THEN PERFORM ccm.fail('not_a_draft'); END IF;
  SELECT * INTO old FROM ccm.message_invites WHERE message_id = _message;
  IF NOT FOUND THEN RETURN false; END IF;
  DELETE FROM ccm.message_invites WHERE message_id = _message;
  DELETE FROM ccm.attachments WHERE attachment_id = old.attachment_id;
  UPDATE ccm.messages SET version = version + 1, updated_at = now() WHERE message_id = _message;
  PERFORM ccm.log(_org, _user, NULL, 'message.invite_removed', 'message', _message::text, '{}'::jsonb, NULL);
  RETURN true;
END $f$;

-- =====================================================================================================
-- Vertretung
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_delegation_create(_org text, _user uuid, _delegate uuid, _mode text, _sender uuid, _ip inet)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE role text; drole text; sc text; did uuid; dmail text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  role := ccm.msgx_role(_org, _user);
  IF role IS NULL THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _mode IS NULL OR _mode NOT IN ('read','send_as','on_behalf') THEN PERFORM ccm.fail('invalid', '{"fields":{"mode":"invalid"}}'); END IF;
  IF _delegate IS NULL OR _delegate = _user THEN PERFORM ccm.fail('invalid', '{"fields":{"user_id":"self"}}'); END IF;
  drole := ccm.msgx_role(_org, _delegate);
  IF drole IS NULL THEN PERFORM ccm.fail('not_found'); END IF;          -- fremder Mandant, inaktiv oder unbekannt
  IF _sender IS NOT NULL THEN
    sc := 'org';
    IF role NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
    IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.org_id = _org AND s.sender_id = _sender) THEN
      PERFORM ccm.fail('not_found');
    END IF;
  ELSE
    sc := 'personal';
    IF _mode = 'read' AND NOT ccm.msgx_can(_org, _user, 'inbox.read') THEN PERFORM ccm.fail('forbidden'); END IF;
    IF _mode <> 'read' THEN
      IF NOT ccm.msgx_can(_org, _user, 'messages.send') THEN PERFORM ccm.fail('forbidden'); END IF;
      IF NOT EXISTS (SELECT 1 FROM ccm.msgx_personal_identity(_org, _user)) THEN
        PERFORM ccm.fail('invalid', '{"code":"no_personal_identity"}');
      END IF;
    END IF;
  END IF;
  IF _mode <> 'read' AND NOT ccm.msgx_can(_org, _delegate, 'messages.send') THEN
    PERFORM ccm.fail('invalid', '{"fields":{"user_id":"cannot_send"}}');
  END IF;
  IF _mode = 'on_behalf' THEN
    SELECT u.email_norm INTO dmail FROM ccm.users u WHERE u.user_id = _delegate;
    IF coalesce(dmail, '') !~ '^[^@\s<>"]+@[^@\s<>"]+\.[^@\s<>"]+$' THEN
      PERFORM ccm.fail('invalid', '{"fields":{"user_id":"email_required"}}');
    END IF;
  END IF;
  IF (SELECT count(*) FROM ccm.delegations WHERE org_id = _org) >= 500 THEN
    PERFORM ccm.fail('limit_reached', '{"limit":"delegations","max":500}');
  END IF;
  INSERT INTO ccm.delegations(org_id, grantor_user, delegate_user, mode, scope, sender_id, created_by)
  VALUES (_org, _user, _delegate, _mode, sc, _sender, _user)
  ON CONFLICT (org_id, delegate_user, scope, (coalesce(sender_id, grantor_user)))
  DO UPDATE SET mode = EXCLUDED.mode, created_by = EXCLUDED.created_by, created_at = now()
  RETURNING delegation_id INTO did;
  PERFORM ccm.log(_org, _user, NULL, 'delegation.granted', 'delegation', did::text,
                  jsonb_build_object('mode', _mode, 'scope', sc, 'delegate', _delegate), _ip);
  RETURN did;
END $f$;

CREATE OR REPLACE FUNCTION ccm.msgx_delegation_delete(_org text, _user uuid, _id uuid, _ip inet)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE role text; d ccm.delegations;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  role := ccm.msgx_role(_org, _user);
  IF role IS NULL THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO d FROM ccm.delegations WHERE org_id = _org AND delegation_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  -- owner/admin: alle; sonst nur eigene (als Gewährender einer persönlichen Vertretung oder als Vertreter)
  IF role NOT IN ('owner','admin') AND NOT ((d.scope = 'personal' AND d.grantor_user = _user) OR d.delegate_user = _user) THEN
    IF d.grantor_user = _user OR d.delegate_user = _user THEN PERFORM ccm.fail('forbidden'); END IF;
    PERFORM ccm.fail('not_found');
  END IF;
  DELETE FROM ccm.delegations WHERE delegation_id = _id;
  PERFORM ccm.log(_org, _user, NULL, 'delegation.revoked', 'delegation', _id::text,
                  jsonb_build_object('mode', d.mode, 'scope', d.scope), _ip);
END $f$;

-- Sichtbar: owner/admin alle; sonst eigene (Gewährender oder Vertreter). Nur Anzeigenamen, Adresse nur der Identität.
CREATE OR REPLACE FUNCTION ccm.msgx_delegations(_org text, _user uuid)
RETURNS TABLE(delegation_id uuid, grantor_id uuid, grantor_name text, delegate_id uuid, delegate_name text, mode text, scope text,
              sender_id uuid, identity_email text, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT d.delegation_id, d.grantor_user, g.display_name, d.delegate_user, dl.display_name, d.mode, d.scope, d.sender_id,
         coalesce(s.from_email, (SELECT p.email FROM ccm.msgx_personal_identity(_org, d.grantor_user) p)), d.created_at
    FROM ccm.delegations d
    JOIN ccm.users g ON g.user_id = d.grantor_user
    JOIN ccm.users dl ON dl.user_id = d.delegate_user
    LEFT JOIN ccm.sender_identities s ON s.sender_id = d.sender_id AND s.org_id = _org
   WHERE ccm.org_guard(_org) AND d.org_id = _org AND ccm.msgx_role(_org, _user) IS NOT NULL
     AND (ccm.msgx_role(_org, _user) IN ('owner','admin') OR d.grantor_user = _user OR d.delegate_user = _user)
   ORDER BY d.created_at DESC
   LIMIT 500 $f$;

-- Mögliche Vertreter (aktive Mitglieder mit messages.send, ohne _user): nur Anzeigenamen
CREATE OR REPLACE FUNCTION ccm.msgx_delegate_candidates(_org text, _user uuid)
RETURNS TABLE(user_id uuid, display_name text, can_send boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT u.user_id, u.display_name,
         EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = mm.role AND p.permission = 'messages.send')
    FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE ccm.org_guard(_org) AND mm.org_id = _org AND mm.status = 'active' AND u.status = 'active' AND u.user_id <> _user
     AND ccm.msgx_role(_org, _user) IS NOT NULL
   ORDER BY u.display_name, u.user_id
   LIMIT 500 $f$;

-- =====================================================================================================
-- Worker: Extras eines Jobs zum Versandzeitpunkt (Identität wird erneut gegen den Einreihenden geprüft)
-- -> NULL | {priority, identity_id?, kind?, mode?, sender_id?, from_email?, from_name?, sender_email?, sender_name?, error?}
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.msgx_job_extras(_job uuid) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE j ccm.send_jobs; m ccm.messages; o ccm.message_options; i record; dl record; res jsonb;
BEGIN
  SELECT * INTO j FROM ccm.send_jobs WHERE job_id = _job;
  IF NOT FOUND OR j.message_id IS NULL THEN RETURN NULL; END IF;
  IF current_setting('ccm.org_id', true) IS DISTINCT FROM j.org_id THEN RETURN NULL; END IF;   -- nur im Mandantenkontext
  SELECT * INTO o FROM ccm.message_options WHERE message_id = j.message_id;
  IF NOT FOUND THEN RETURN NULL; END IF;
  res := jsonb_build_object('priority', o.priority);
  IF o.identity_id IS NULL THEN RETURN res; END IF;
  SELECT * INTO m FROM ccm.messages WHERE message_id = j.message_id;
  SELECT * INTO i FROM ccm.msgx_identities(j.org_id, m.queued_by) x WHERE x.identity_id = o.identity_id;
  IF NOT FOUND THEN RETURN res || '{"error":"identity_not_allowed"}'::jsonb; END IF;
  res := res || jsonb_build_object('identity_id', i.identity_id, 'kind', i.kind, 'mode', i.mode, 'sender_id', i.sender_id,
                                   'from_email', i.email, 'from_name', i.display_name);
  IF i.mode = 'on_behalf' THEN
    SELECT u.email_norm, u.display_name INTO dl FROM ccm.users u WHERE u.user_id = m.queued_by;
    res := res || jsonb_build_object('sender_email', dl.email_norm, 'sender_name', dl.display_name);
  END IF;
  RETURN res;
END $f$;

-- =====================================================================================================
-- Funktionsrechte
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.msgx_role(text, uuid), ccm.msgx_can(text, uuid, text), ccm.msgx_personal_identity(text, uuid),
  ccm.msgx_identities(text, uuid),
  ccm.msgx_set_mode(text, uuid, uuid, int, text, jsonb, jsonb, jsonb, uuid[], text[], text, text),
  ccm.msgx_enqueue(text, uuid, uuid, uuid, int, int, text, bytea, inet), ccm.msgx_recall(text, uuid, uuid, boolean, inet),
  ccm.msgx_invite_set(text, uuid, uuid, bytea, text, jsonb), ccm.msgx_invite_remove(text, uuid, uuid),
  ccm.msgx_delegation_create(text, uuid, uuid, text, uuid, inet), ccm.msgx_delegation_delete(text, uuid, uuid, inet),
  ccm.msgx_delegations(text, uuid), ccm.msgx_delegate_candidates(text, uuid), ccm.msgx_job_extras(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.msgx_identities(text, uuid),
  ccm.msgx_set_mode(text, uuid, uuid, int, text, jsonb, jsonb, jsonb, uuid[], text[], text, text),
  ccm.msgx_enqueue(text, uuid, uuid, uuid, int, int, text, bytea, inet), ccm.msgx_recall(text, uuid, uuid, boolean, inet),
  ccm.msgx_invite_set(text, uuid, uuid, bytea, text, jsonb), ccm.msgx_invite_remove(text, uuid, uuid),
  ccm.msgx_delegation_create(text, uuid, uuid, text, uuid, inet), ccm.msgx_delegation_delete(text, uuid, uuid, inet),
  ccm.msgx_delegations(text, uuid), ccm.msgx_delegate_candidates(text, uuid) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.msgx_job_extras(uuid) TO ccm_worker;
RESET ROLE;
