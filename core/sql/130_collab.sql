-- Strang Zusammenarbeit (Stufe 4): interne Kommentare mit Erwähnungen, Benachrichtigungen, Zuweisung, Bearbeitungsstatus,
-- gemeinsame Entwürfe mit weicher Sperre, Freigabeprozess vor dem Versand, Verlauf je Element.
--
-- Generischer Elementbezug (item_kind, item_id):
--   conversation   -> ccm.conversations.conversation_id (Org-Posteingang, Resend Inbound)
--   message        -> ccm.messages.message_id (Entwürfe, Gesendete)
--   mailbox_thread -> '<mailbox_id>:<thread key>' (persönliche/gemeinsame Postfächer über das spätere IMAP-Gateway).
--                     Hier nur Formatprüfung; Existenz und Zugriff prüft der Gateway-Strang (siehe docs/lovable/ccm4-zusammenarbeit.md).
-- Kein Fremdschlüssel auf die Elemente: Endgültiges Löschen (Postfach-Strang) darf nie an Zusammenarbeitsdaten scheitern.
-- Verwaiste Daten räumt der Worker auf (ccm.collab_housekeeping).
--
-- Versand: Freigaben führen den Versand ausschließlich über ccm.enqueue_message aus (alle Limits, Idempotenz,
-- Klassifizierung, Testmodus) – mit dem Idempotency-Key und den Bestätigungsdaten der ursprünglichen Sendeanfrage und im
-- Namen der anfragenden Person. Jede Änderung der Nachricht nach der Anfrage bricht die Freigabe ab (Trigger + Hash).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['collab.comment','collab.assign','approvals.decide']),
  ('admin',  ARRAY['collab.comment','collab.assign','approvals.decide']),
  ('sender', ARRAY['collab.comment','collab.assign'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- Wer eine Nachricht zuletzt bearbeitet hat (gesetzt von PATCH /api/messages/{id}, docs/patches/collab-send-approval.patch)
ALTER TABLE ccm.messages ADD COLUMN IF NOT EXISTS last_edited_by uuid;
GRANT UPDATE (last_edited_by) ON ccm.messages TO ccm_app;

-- =====================================================================================================
-- Elementbezug: Formatprüfung (unveränderlich, auch in CHECK-Bedingungen)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.collab_item_id_ok(_kind text, _id text) RETURNS boolean
LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT CASE _kind
    WHEN 'conversation' THEN _id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    WHEN 'message' THEN _id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    WHEN 'mailbox_thread' THEN _id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}:[A-Za-z0-9._~@+=-]{1,200}$'
    ELSE false END $f$;

-- =====================================================================================================
-- Einstellungen je Organisation (Freigabepflicht)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.collab_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  -- none | all_external (Empfänger außerhalb der eigenen Domains/Mitglieder) | marketing_only (Werbung oder Serienversand)
  -- | role_sender (alles von Personen mit Rolle sender)
  require_approval_for text NOT NULL DEFAULT 'none'
    CHECK (require_approval_for IN ('none','all_external','marketing_only','role_sender')),
  approver_ids uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(approver_ids) <= 50),   -- zusätzlich zu owner/admin
  approvers_exempt boolean NOT NULL DEFAULT true,       -- Freigebende brauchen selbst keine Freigabe
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now());

-- =====================================================================================================
-- Zustand je Element: Bearbeitungsstatus und Zuweisung
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.collab_items (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  item_kind text NOT NULL CHECK (item_kind IN ('conversation','message','mailbox_thread')),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  -- Werte wie die Lovable-Oberfläche: open | in_progress | waiting (auf Kunde) | done.
  -- Zurückstellen (Snooze) ist je Person: ccm.collab_snoozes (Unterhaltungen) bzw. Webmail-Strang (Postfach-Fäden).
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','waiting','done')),
  tags text[] NOT NULL DEFAULT '{}' CHECK (cardinality(tags) <= 20),   -- Org-Schlagwörter (nur Unterhaltungen)
  assignee_id uuid REFERENCES ccm.users(user_id),
  assigned_by uuid, assigned_at timestamptz,
  status_changed_by uuid, status_changed_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, item_kind, item_id),
  CHECK (item_kind = 'conversation' OR tags = '{}'));
CREATE INDEX IF NOT EXISTS collab_items_tags ON ccm.collab_items USING gin (tags) WHERE tags <> '{}';

-- Markierung (Stern) je Person, nur Org-Posteingang
CREATE TABLE IF NOT EXISTS ccm.collab_stars (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  item_kind text NOT NULL CHECK (item_kind = 'conversation'),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id, item_kind, item_id));

-- Zurückstellen je Person bis zu einem Zeitpunkt (Worker-Runde ccm.collab_unsnooze leert abgelaufene Einträge)
CREATE TABLE IF NOT EXISTS ccm.collab_snoozes (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  item_kind text NOT NULL CHECK (item_kind = 'conversation'),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  snoozed_until timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id, item_kind, item_id));
CREATE INDEX IF NOT EXISTS collab_snoozes_due ON ccm.collab_snoozes(snoozed_until);

-- Benachrichtigungseinstellungen je Person und Organisation (eine Quelle, auch für den Webmail-Strang).
-- mentions/assignments wirken auf die Benachrichtigungen dieses Strangs; new_mail, campaign_done und digest werden hier nur
-- gespeichert (Erzeuger: Posteingang/Kampagnen/Zusammenfassung folgen).
CREATE TABLE IF NOT EXISTS ccm.notification_prefs (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  new_mail boolean NOT NULL DEFAULT true,
  mentions boolean NOT NULL DEFAULT true,
  assignments boolean NOT NULL DEFAULT true,
  campaign_done boolean NOT NULL DEFAULT true,
  digest boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id));
CREATE INDEX IF NOT EXISTS collab_items_assignee ON ccm.collab_items(org_id, assignee_id, status) WHERE assignee_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS collab_items_updated ON ccm.collab_items(org_id, item_kind, updated_at DESC);

-- =====================================================================================================
-- Interne Kommentare (nie nach außen). body_md = Quelltext mit @[user_id], body_html = bereinigt (API)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.collab_comments (
  comment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  item_kind text NOT NULL CHECK (item_kind IN ('conversation','message','mailbox_thread')),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  author_id uuid NOT NULL REFERENCES ccm.users(user_id),
  body_md text NOT NULL CHECK (length(body_md) <= 10000),
  body_html text NOT NULL CHECK (length(body_html) <= 60000),
  mentions uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(mentions) <= 20),
  version int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  edited_at timestamptz,
  deleted_at timestamptz,
  CHECK (deleted_at IS NULL OR (body_md = '' AND body_html = '' AND mentions = '{}')));
CREATE INDEX IF NOT EXISTS collab_comments_item ON ccm.collab_comments(org_id, item_kind, item_id, created_at, comment_id);

-- Bearbeitungsverlauf: alter Stand vor jeder Änderung/Löschung (nur ergänzen)
CREATE TABLE IF NOT EXISTS ccm.collab_comment_revisions (
  revision_id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  comment_id uuid NOT NULL REFERENCES ccm.collab_comments(comment_id) ON DELETE CASCADE,
  version int NOT NULL,
  body_md text NOT NULL, body_html text NOT NULL, mentions uuid[] NOT NULL DEFAULT '{}',
  change text NOT NULL CHECK (change IN ('edit','delete')),
  changed_by uuid NOT NULL,
  changed_at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE INDEX IF NOT EXISTS collab_comment_revisions_c ON ccm.collab_comment_revisions(comment_id, version);

-- Zweite Sperre: Bearbeiten/Löschen nur binnen 15 Minuten nach dem Anlegen, nie nach dem Löschen, Bezug unveränderlich
CREATE OR REPLACE FUNCTION ccm.collab_comment_guard() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  IF OLD.deleted_at IS NOT NULL OR OLD.created_at < now() - interval '15 minutes' THEN
    RAISE EXCEPTION 'ccm:edit_window_closed';
  END IF;
  IF NEW.org_id <> OLD.org_id OR NEW.item_kind <> OLD.item_kind OR NEW.item_id <> OLD.item_id OR NEW.author_id <> OLD.author_id
     OR NEW.created_at <> OLD.created_at OR NEW.version <> OLD.version + 1 THEN
    RAISE EXCEPTION 'ccm:invalid';
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS collab_comment_guard ON ccm.collab_comments;
CREATE TRIGGER collab_comment_guard BEFORE UPDATE ON ccm.collab_comments FOR EACH ROW EXECUTE FUNCTION ccm.collab_comment_guard();

-- =====================================================================================================
-- Verlauf je Element (nur ergänzen; Mail-Ereignisse kommen beim Lesen aus Posteingang/Versand dazu)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.collab_activity (
  activity_id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  item_kind text NOT NULL CHECK (item_kind IN ('conversation','message','mailbox_thread')),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  actor_id uuid,                                        -- NULL = System
  kind text NOT NULL CHECK (kind IN ('comment','comment_edited','comment_deleted','assigned','unassigned','status',
                                     'approval_requested','approval_approved','approval_rejected','approval_cancelled',
                                     'approval_withdrawn','draft_shared','draft_unshared','draft_lock_taken','tags')),
  data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(data::text) <= 2000),   -- nur IDs/Werte, keine Inhalte
  at timestamptz NOT NULL DEFAULT clock_timestamp());
CREATE INDEX IF NOT EXISTS collab_activity_item ON ccm.collab_activity(org_id, item_kind, item_id, at DESC, activity_id DESC);
CREATE INDEX IF NOT EXISTS collab_activity_at ON ccm.collab_activity(org_id, at);

CREATE OR REPLACE FUNCTION ccm.collab_append_only() RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $f$
BEGIN
  RAISE EXCEPTION 'ccm:append_only';
END $f$;
DROP TRIGGER IF EXISTS collab_activity_append_only ON ccm.collab_activity;
CREATE TRIGGER collab_activity_append_only BEFORE UPDATE ON ccm.collab_activity FOR EACH ROW EXECUTE FUNCTION ccm.collab_append_only();
DROP TRIGGER IF EXISTS collab_revisions_append_only ON ccm.collab_comment_revisions;
CREATE TRIGGER collab_revisions_append_only BEFORE UPDATE ON ccm.collab_comment_revisions FOR EACH ROW EXECUTE FUNCTION ccm.collab_append_only();

-- =====================================================================================================
-- Benachrichtigungen je Person (Kanal heute: in der App; E-Mail-Zusammenfassung später, siehe Lovable-Brief)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.notifications (
  notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  kind text NOT NULL CHECK (kind IN ('mention','assignment','status_change','approval_request','approval_decision',
                                     'comment_on_assigned')),
  item_kind text NOT NULL CHECK (item_kind IN ('conversation','message','mailbox_thread')),
  item_id text NOT NULL CHECK (ccm.collab_item_id_ok(item_kind, item_id)),
  actor_id uuid,
  data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(data::text) <= 2000),   -- nur IDs/Werte, keine Inhalte
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  read_at timestamptz);
CREATE INDEX IF NOT EXISTS notifications_user ON ccm.notifications(org_id, user_id, created_at DESC, notification_id DESC);
CREATE INDEX IF NOT EXISTS notifications_unread ON ccm.notifications(org_id, user_id) WHERE read_at IS NULL;

-- =====================================================================================================
-- Gemeinsame Entwürfe: Teilen mit bestimmten Mitgliedern (shared_with, leer = nicht geteilt) und weiche Sperre (wer gerade bearbeitet; verfällt ohne Lebenszeichen nach 2 Min.)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.collab_drafts (
  message_id uuid PRIMARY KEY REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  shared_with uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(shared_with) <= 50),
  shared_by uuid, shared_at timestamptz,
  lock_user uuid REFERENCES ccm.users(user_id),
  lock_acquired_at timestamptz,
  lock_expires_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((lock_user IS NULL) = (lock_expires_at IS NULL)));
CREATE INDEX IF NOT EXISTS collab_drafts_shared ON ccm.collab_drafts(org_id, updated_at DESC) WHERE shared_with <> '{}';

-- =====================================================================================================
-- Freigabeanfragen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.approval_requests (
  approval_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  message_id uuid NOT NULL REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  -- requested = freiwillige Anfrage ohne Pflichtregel (POST /api/collab/items/message/{id}/approval)
  rule text NOT NULL CHECK (rule IN ('all_external','marketing_only','role_sender','requested')),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','cancelled','withdrawn')),
  requested_by uuid NOT NULL REFERENCES ccm.users(user_id),
  requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  approver_id uuid REFERENCES ccm.users(user_id),       -- gewünschte freigebende Person (optional; nur sie wird benachrichtigt)
  note text CHECK (length(note) <= 2000),               -- Notiz der anfragenden Person (reiner Text)
  idempotency_key uuid NOT NULL,                        -- Schlüssel der ursprünglichen Sendeanfrage
  confirm jsonb NOT NULL,                               -- {version, recipient_count, classification, accept_warnings}
  fingerprint bytea NOT NULL,                           -- wie /send (ccm.enqueue_message: Idempotenz)
  message_version int NOT NULL,
  content_hash bytea NOT NULL,                          -- ccm.collab_message_hash zum Zeitpunkt der Anfrage
  decided_by uuid, decided_at timestamptz,
  decision_comment text CHECK (length(decision_comment) <= 2000),
  cancel_reason text CHECK (cancel_reason IN ('edited','sent','trashed')),
  result jsonb,                                         -- Ergebnis von ccm.enqueue_message
  executed_at timestamptz,
  UNIQUE (org_id, idempotency_key));
CREATE UNIQUE INDEX IF NOT EXISTS approval_one_pending ON ccm.approval_requests(message_id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS approval_requests_list ON ccm.approval_requests(org_id, status, requested_at DESC);

-- =====================================================================================================
-- Row-Level-Security
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['collab_settings','collab_items','collab_comments','collab_comment_revisions','collab_activity',
                           'notifications','collab_drafts','approval_requests','collab_stars','collab_snoozes',
                           'notification_prefs'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- =====================================================================================================
-- Mitglieder, Rollen, Freigebende
-- =====================================================================================================
-- Darf _user Freigaben entscheiden? (aktives Mitglied mit approvals.decide oder in collab_settings.approver_ids)
CREATE OR REPLACE FUNCTION ccm.collab_can_decide(_org text, _user uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (
    SELECT 1 FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
     WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active'
       AND (EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = mm.role AND p.permission = 'approvals.decide')
            OR _user = ANY (coalesce((SELECT s.approver_ids FROM ccm.collab_settings s WHERE s.org_id = _org), '{}'::uuid[])))) $f$;

-- Rolle/Rechte einer Person (für die erneute Versandprüfung im Namen der anfragenden Person)
CREATE OR REPLACE FUNCTION ccm.collab_actor(_org text, _user uuid)
RETURNS TABLE(user_id uuid, role text, permissions text[], is_approver boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT mm.user_id, mm.role, ARRAY(SELECT p.permission FROM ccm.role_permissions p WHERE p.role = mm.role ORDER BY 1),
         ccm.collab_can_decide(_org, _user)
    FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE ccm.org_guard(_org) AND mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active' $f$;

-- Aktive Mitglieder für Erwähnungen und Zuweisung (alle Rollen dürfen lesen; ohne E-Mail-Adressen)
CREATE OR REPLACE FUNCTION ccm.collab_members(_org text)
RETURNS TABLE(user_id uuid, display_name text, role text, is_approver boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT u.user_id, u.display_name, mm.role, ccm.collab_can_decide(_org, u.user_id)
    FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE ccm.org_guard(_org) AND mm.org_id = _org AND mm.status = 'active' AND u.status = 'active'
   ORDER BY lower(u.display_name), u.user_id $f$;

-- Anzeigenamen (auch ehemaliger Mitglieder dieser Organisation) für Verlauf und Kommentare
CREATE OR REPLACE FUNCTION ccm.collab_user_names(_org text, _ids uuid[])
RETURNS TABLE(user_id uuid, display_name text, active boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT u.user_id, u.display_name, (mm.status = 'active' AND u.status = 'active')
    FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE ccm.org_guard(_org) AND mm.org_id = _org AND u.user_id = ANY (_ids) $f$;

-- Benachrichtigungen aus SQL (Freigaben): nur aktive Mitglieder, nie an die handelnde Person
CREATE OR REPLACE FUNCTION ccm.collab_notify(_org text, _users uuid[], _kind text, _ikind text, _iid text, _actor uuid, _data jsonb)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  INSERT INTO ccm.notifications(org_id, user_id, kind, item_kind, item_id, actor_id, data)
  SELECT _org, x.u, _kind, _ikind, _iid, _actor, coalesce(_data, '{}'::jsonb)
    FROM (SELECT DISTINCT unnest(_users) AS u) x
    JOIN ccm.memberships mm ON mm.org_id = _org AND mm.user_id = x.u AND mm.status = 'active'
    JOIN ccm.users uu ON uu.user_id = x.u AND uu.status = 'active'
    LEFT JOIN ccm.notification_prefs np ON np.org_id = _org AND np.user_id = x.u
   WHERE x.u IS NOT NULL AND x.u IS DISTINCT FROM _actor
     AND CASE WHEN _kind = 'mention' THEN coalesce(np.mentions, true)
              WHEN _kind IN ('assignment','status_change','comment_on_assigned') THEN coalesce(np.assignments, true)
              ELSE true END;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Freigabe: Regel, Inhalts-Hash, Anfrage, Entscheidung
-- =====================================================================================================
-- Hash über alles, was den Versand bestimmt. Gleicher Hash = unveränderte Nachricht.
CREATE OR REPLACE FUNCTION ccm.collab_message_hash(_org text, _message uuid) RETURNS bytea
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT public.digest(convert_to(jsonb_build_object(
           'v', m.version, 'mode', m.mode, 'c', m.classification, 'd', m.declaration_regular, 's', m.subject, 'b', m.body_html,
           'to', m.to_addrs, 'cc', m.cc_addrs, 'bcc', m.bcc_addrs, 'ids', m.recipient_contact_ids, 'tags', m.recipient_tags,
           'f', m.mailbox_folder,
           'att', ARRAY(SELECT a.attachment_id::text FROM ccm.message_attachments a WHERE a.message_id = m.message_id
                         ORDER BY a.position, a.attachment_id))::text, 'UTF8'), 'sha256')
    FROM ccm.messages m WHERE ccm.org_guard(_org) AND m.org_id = _org AND m.message_id = _message $f$;

-- Welche Regel verlangt für diesen Versand durch _user eine Freigabe? NULL = keine.
CREATE OR REPLACE FUNCTION ccm.collab_approval_rule(_org text, _user uuid, _message uuid) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.collab_settings; m ccm.messages; _role text;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO s FROM ccm.collab_settings WHERE org_id = _org;
  IF NOT FOUND OR s.require_approval_for = 'none' THEN RETURN NULL; END IF;
  SELECT mm.role INTO _role FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
   WHERE mm.org_id = _org AND mm.user_id = _user AND mm.status = 'active' AND u.status = 'active';
  IF _role IS NULL THEN RETURN NULL; END IF;                 -- ccm.enqueue_message lehnt ab
  IF s.approvers_exempt AND ccm.collab_can_decide(_org, _user) THEN RETURN NULL; END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF s.require_approval_for = 'role_sender' THEN
    RETURN CASE WHEN _role = 'sender' THEN 'role_sender' END;
  ELSIF s.require_approval_for = 'marketing_only' THEN
    RETURN CASE WHEN m.classification = 'marketing' OR m.mode = 'individual' THEN 'marketing_only' END;
  ELSIF s.require_approval_for = 'all_external' THEN
    -- extern = Empfänger, deren Domain keine Absender-/Antwortdomain der Organisation ist und die kein Mitglied sind
    IF EXISTS (
      SELECT 1 FROM ccm.resolve_recipients(_org, _message) r
       WHERE NOT r.suppressed
         AND split_part(r.email_norm, '@', 2) NOT IN (
               SELECT si.domain FROM ccm.sender_identities si WHERE si.org_id = _org
               UNION SELECT split_part(si.from_email, '@', 2) FROM ccm.sender_identities si WHERE si.org_id = _org
               UNION SELECT split_part(si.reply_to, '@', 2) FROM ccm.sender_identities si
                      WHERE si.org_id = _org AND si.reply_to IS NOT NULL)
         AND r.email_norm NOT IN (
               SELECT u.email_norm FROM ccm.memberships mm JOIN ccm.users u USING (user_id)
                WHERE mm.org_id = _org AND mm.status = 'active' AND u.email_norm IS NOT NULL)) THEN
      RETURN 'all_external';
    END IF;
  END IF;
  RETURN NULL;
END $f$;

-- Sendeanfrage, die eine Freigabe braucht. -> {required:false} | {required:true, approval_id, status, replay, rule}
-- _explicit = Anfrage aus der Oberfläche (POST …/approval): auch ohne Pflichtregel (rule 'requested'), Entwurf Pflicht.
DROP FUNCTION IF EXISTS ccm.collab_approval_request(text, uuid, uuid, uuid, jsonb, bytea, inet);
CREATE OR REPLACE FUNCTION ccm.collab_approval_request(_org text, _user uuid, _message uuid, _idem uuid, _confirm jsonb,
                                                       _fp bytea, _ip inet, _approver uuid DEFAULT NULL,
                                                       _note text DEFAULT NULL, _explicit boolean DEFAULT false) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.messages; prev ccm.approval_requests; rule text; aid uuid; approvers uuid[];
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO m FROM ccm.messages WHERE org_id = _org AND message_id = _message FOR UPDATE;
  IF NOT FOUND OR m.mailbox_folder = 'deleted' THEN PERFORM ccm.fail('not_found'); END IF;
  IF m.state <> 'draft' THEN
    IF _explicit THEN PERFORM ccm.fail('not_a_draft'); END IF;
    RETURN jsonb_build_object('required', false);                                     -- Versandweg entscheidet (Wiederholung)
  END IF;
  rule := ccm.collab_approval_rule(_org, _user, _message);
  IF rule IS NULL AND _explicit THEN rule := 'requested'; END IF;
  IF rule IS NULL THEN RETURN jsonb_build_object('required', false); END IF;
  IF _approver IS NOT NULL AND (_approver = _user OR NOT ccm.collab_can_decide(_org, _approver)) THEN
    PERFORM ccm.fail('invalid', '{"fields":{"approver_id":"not_an_approver"}}');
  END IF;
  IF m.mailbox_folder <> 'main' THEN
    PERFORM ccm.fail('send_blocked', '{"blockers":[{"code":"message_in_trash","count":0,"sample":[]}]}');
  END IF;
  IF m.version IS DISTINCT FROM (_confirm->>'version')::int THEN
    PERFORM ccm.fail('version_conflict');
  END IF;
  -- Idempotenz: gleicher Schlüssel = gleiche Anfrage
  SELECT * INTO prev FROM ccm.approval_requests WHERE org_id = _org AND idempotency_key = _idem;
  IF FOUND THEN
    IF prev.message_id = _message AND prev.fingerprint = _fp THEN
      IF prev.status IN ('pending','approved') THEN
        RETURN jsonb_build_object('required', true, 'replay', true, 'approval_id', prev.approval_id, 'status', prev.status,
                                  'rule', prev.rule);
      END IF;
      PERFORM ccm.fail('approval_closed', jsonb_build_object('approval_id', prev.approval_id, 'status', prev.status));
    END IF;
    PERFORM ccm.fail('idempotency_key_reused');
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.messages x WHERE x.org_id = _org AND x.idempotency_key = _idem) THEN
    PERFORM ccm.fail('idempotency_key_reused');
  END IF;
  SELECT approval_id INTO aid FROM ccm.approval_requests WHERE message_id = _message AND status = 'pending';
  IF FOUND THEN PERFORM ccm.fail('approval_pending', jsonb_build_object('approval_id', aid)); END IF;

  INSERT INTO ccm.approval_requests(org_id, message_id, rule, requested_by, approver_id, note, idempotency_key, confirm,
                                    fingerprint, message_version, content_hash)
  VALUES (_org, _message, rule, _user, _approver, nullif(btrim(coalesce(_note, '')), ''), _idem,
          jsonb_build_object('version', m.version, 'recipient_count', (_confirm->>'recipient_count')::int,
                             'classification', _confirm->>'classification',
                             'accept_warnings', coalesce(_confirm->'accept_warnings', '[]'::jsonb)),
          _fp, m.version, ccm.collab_message_hash(_org, _message))
  RETURNING approval_id INTO aid;
  INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
  VALUES (_org, 'message', _message::text, _user, 'approval_requested', jsonb_build_object('approval_id', aid, 'rule', rule));
  approvers := CASE WHEN _approver IS NOT NULL THEN ARRAY[_approver]
                    ELSE ARRAY(SELECT mm.user_id FROM ccm.memberships mm WHERE mm.org_id = _org AND mm.status = 'active'
                                 AND ccm.collab_can_decide(_org, mm.user_id)) END;
  PERFORM ccm.collab_notify(_org, approvers, 'approval_request', 'message', _message::text, _user,
                            jsonb_build_object('approval_id', aid, 'rule', rule));
  PERFORM ccm.log(_org, _user, NULL, 'approval.requested', 'message', _message::text, jsonb_build_object('approval_id', aid,
                  'rule', rule, 'recipients', (_confirm->>'recipient_count')::int), _ip);
  RETURN jsonb_build_object('required', true, 'replay', false, 'approval_id', aid, 'status', 'pending', 'rule', rule);
END $f$;

-- Gemeinsame Prüfung für Entscheidungen: Zeile gesperrt, Recht, nicht die eigene Anfrage, noch offen
CREATE OR REPLACE FUNCTION ccm.collab_approval_lock(_org text, _user uuid, _approval uuid) RETURNS ccm.approval_requests
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.approval_requests;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.approval_requests WHERE approval_id = _approval AND org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF NOT ccm.collab_can_decide(_org, _user) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF a.requested_by = _user THEN PERFORM ccm.fail('forbidden', '{"reason":"own_request"}'); END IF;
  IF a.status <> 'pending' THEN PERFORM ccm.fail('approval_not_pending', jsonb_build_object('status', a.status)); END IF;
  RETURN a;
END $f$;

-- Freigeben und sofort über ccm.enqueue_message einreihen (im Namen der anfragenden Person, ursprünglicher Schlüssel).
-- Inhalt geändert -> Anfrage wird abgebrochen, Ergebnis {status:'stale'} (die API antwortet 409 approval_stale).
CREATE OR REPLACE FUNCTION ccm.collab_approval_execute(_org text, _user uuid, _approval uuid, _comment text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.approval_requests; r jsonb;
BEGIN
  a := ccm.collab_approval_lock(_org, _user, _approval);
  PERFORM 1 FROM ccm.messages WHERE message_id = a.message_id AND org_id = _org FOR UPDATE;
  IF ccm.collab_message_hash(_org, a.message_id) IS DISTINCT FROM a.content_hash THEN
    UPDATE ccm.approval_requests SET status = 'cancelled', cancel_reason = 'edited', decided_at = now()
     WHERE approval_id = a.approval_id;
    INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
    VALUES (_org, 'message', a.message_id::text, NULL, 'approval_cancelled',
            jsonb_build_object('approval_id', a.approval_id, 'reason', 'edited'));
    PERFORM ccm.collab_notify(_org, ARRAY[a.requested_by], 'approval_decision', 'message', a.message_id::text, NULL,
                              jsonb_build_object('approval_id', a.approval_id, 'decision', 'cancelled', 'reason', 'edited'));
    RETURN jsonb_build_object('status', 'stale', 'approval_id', a.approval_id);
  END IF;
  -- erst Status setzen: der Trigger auf ccm.messages bricht nur offene Anfragen ab
  UPDATE ccm.approval_requests SET status = 'approved', decided_by = _user, decided_at = now(),
         decision_comment = nullif(btrim(coalesce(_comment, '')), '')
   WHERE approval_id = a.approval_id;
  r := ccm.enqueue_message(_org, a.requested_by, a.message_id, a.idempotency_key, a.message_version,
                           (a.confirm->>'recipient_count')::int, a.confirm->>'classification', a.fingerprint, _ip);
  UPDATE ccm.approval_requests SET result = r, executed_at = now() WHERE approval_id = a.approval_id;
  INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
  VALUES (_org, 'message', a.message_id::text, _user, 'approval_approved',
          jsonb_build_object('approval_id', a.approval_id, 'has_comment', _comment IS NOT NULL AND btrim(_comment) <> ''));
  PERFORM ccm.collab_notify(_org, ARRAY[a.requested_by], 'approval_decision', 'message', a.message_id::text, _user,
                            jsonb_build_object('approval_id', a.approval_id, 'decision', 'approved'));
  PERFORM ccm.log(_org, _user, NULL, 'approval.approved', 'message', a.message_id::text,
                  jsonb_build_object('approval_id', a.approval_id, 'requested_by', a.requested_by), _ip);
  RETURN jsonb_build_object('status', 'approved', 'approval_id', a.approval_id, 'result', r);
END $f$;

CREATE OR REPLACE FUNCTION ccm.collab_approval_reject(_org text, _user uuid, _approval uuid, _comment text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.approval_requests;
BEGIN
  a := ccm.collab_approval_lock(_org, _user, _approval);
  UPDATE ccm.approval_requests SET status = 'rejected', decided_by = _user, decided_at = now(),
         decision_comment = nullif(btrim(coalesce(_comment, '')), '')
   WHERE approval_id = a.approval_id;
  INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
  VALUES (_org, 'message', a.message_id::text, _user, 'approval_rejected', jsonb_build_object('approval_id', a.approval_id));
  PERFORM ccm.collab_notify(_org, ARRAY[a.requested_by], 'approval_decision', 'message', a.message_id::text, _user,
                            jsonb_build_object('approval_id', a.approval_id, 'decision', 'rejected'));
  PERFORM ccm.log(_org, _user, NULL, 'approval.rejected', 'message', a.message_id::text,
                  jsonb_build_object('approval_id', a.approval_id, 'requested_by', a.requested_by), _ip);
  RETURN jsonb_build_object('status', 'rejected', 'approval_id', a.approval_id);
END $f$;

-- Zurückziehen durch die anfragende Person
CREATE OR REPLACE FUNCTION ccm.collab_approval_withdraw(_org text, _user uuid, _approval uuid, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a ccm.approval_requests;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO a FROM ccm.approval_requests WHERE approval_id = _approval AND org_id = _org FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF a.requested_by <> _user THEN PERFORM ccm.fail('forbidden'); END IF;
  IF a.status <> 'pending' THEN PERFORM ccm.fail('approval_not_pending', jsonb_build_object('status', a.status)); END IF;
  UPDATE ccm.approval_requests SET status = 'withdrawn', decided_at = now() WHERE approval_id = a.approval_id;
  INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
  VALUES (_org, 'message', a.message_id::text, _user, 'approval_withdrawn', jsonb_build_object('approval_id', a.approval_id));
  PERFORM ccm.log(_org, _user, NULL, 'approval.withdrawn', 'message', a.message_id::text,
                  jsonb_build_object('approval_id', a.approval_id), _ip);
  RETURN jsonb_build_object('status', 'withdrawn', 'approval_id', a.approval_id);
END $f$;

-- Jede Änderung eines Entwurfs (Version, Papierkorb) oder ein Versand auf anderem Weg bricht offene Freigaben ab
CREATE OR REPLACE FUNCTION ccm.collab_msg_changed() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a record; why text;
BEGIN
  why := CASE WHEN NEW.state <> 'draft' THEN 'sent' WHEN NEW.mailbox_folder <> 'main' THEN 'trashed' ELSE 'edited' END;
  FOR a IN UPDATE ccm.approval_requests SET status = 'cancelled', cancel_reason = why, decided_at = now()
            WHERE message_id = NEW.message_id AND status = 'pending' RETURNING approval_id, requested_by
  LOOP
    INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
    VALUES (NEW.org_id, 'message', NEW.message_id::text, NEW.last_edited_by, 'approval_cancelled',
            jsonb_build_object('approval_id', a.approval_id, 'reason', why));
    PERFORM ccm.collab_notify(NEW.org_id, ARRAY[a.requested_by], 'approval_decision', 'message', NEW.message_id::text,
                              NEW.last_edited_by, jsonb_build_object('approval_id', a.approval_id, 'decision', 'cancelled',
                                                                     'reason', why));
    PERFORM ccm.log(NEW.org_id, NEW.last_edited_by, CASE WHEN NEW.last_edited_by IS NULL THEN 'system' END,
                    'approval.cancelled', 'message', NEW.message_id::text,
                    jsonb_build_object('approval_id', a.approval_id, 'reason', why), NULL);
  END LOOP;
  RETURN NULL;
END $f$;
DROP TRIGGER IF EXISTS collab_msg_changed ON ccm.messages;
CREATE TRIGGER collab_msg_changed AFTER UPDATE ON ccm.messages FOR EACH ROW
  WHEN (OLD.state = 'draft' AND (OLD.version IS DISTINCT FROM NEW.version OR NEW.state <> 'draft'
                                  OR OLD.mailbox_folder IS DISTINCT FROM NEW.mailbox_folder))
  EXECUTE FUNCTION ccm.collab_msg_changed();

-- =====================================================================================================
-- Worker: Aufräumen (Benachrichtigungen, verwaiste Zusammenarbeitsdaten endgültig gelöschter Elemente, alte Sperren)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.collab_housekeeping() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := 0; k int;
BEGIN
  DELETE FROM ccm.notifications WHERE (read_at IS NOT NULL AND read_at < now() - interval '90 days')
                                   OR created_at < now() - interval '180 days';
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  -- Elemente, die es nicht mehr gibt (Postfach: endgültig gelöscht oder inhaltsleere Hülle)
  CREATE TEMP TABLE IF NOT EXISTS _gone (org_id text, item_kind text, item_id text) ON COMMIT DROP;
  TRUNCATE pg_temp._gone;
  INSERT INTO pg_temp._gone
  SELECT DISTINCT x.org_id, x.item_kind, x.item_id FROM (
      SELECT org_id, item_kind, item_id FROM ccm.collab_items
      UNION SELECT org_id, item_kind, item_id FROM ccm.collab_comments
      UNION SELECT org_id, item_kind, item_id FROM ccm.collab_activity
      UNION SELECT org_id, item_kind, item_id FROM ccm.notifications
      UNION SELECT org_id, item_kind, item_id FROM ccm.collab_stars
      UNION SELECT org_id, item_kind, item_id FROM ccm.collab_snoozes) x
   WHERE (x.item_kind = 'conversation' AND NOT EXISTS (SELECT 1 FROM ccm.conversations c
                                                      WHERE c.conversation_id::text = x.item_id AND c.org_id = x.org_id))
      OR (x.item_kind = 'message' AND NOT EXISTS (SELECT 1 FROM ccm.messages m WHERE m.message_id::text = x.item_id
                                                  AND m.org_id = x.org_id AND m.mailbox_folder <> 'deleted'))
   LIMIT 1000;
  DELETE FROM ccm.collab_comments c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  DELETE FROM ccm.collab_items c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  DELETE FROM ccm.collab_activity c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  DELETE FROM ccm.notifications c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  DELETE FROM ccm.collab_stars c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  DELETE FROM ccm.collab_snoozes c USING pg_temp._gone g
   WHERE c.org_id = g.org_id AND c.item_kind = g.item_kind AND c.item_id = g.item_id;
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  -- abgelaufene Sperren entfernen (wirken ohnehin nicht mehr)
  UPDATE ccm.collab_drafts SET lock_user = NULL, lock_expires_at = NULL, lock_acquired_at = NULL
   WHERE lock_expires_at < now() - interval '1 hour';
  GET DIAGNOSTICS k = ROW_COUNT; n := n + k;
  RETURN n;
END $f$;

-- Worker: abgelaufenes Zurückstellen aufheben (Unterhaltung erscheint wieder im Posteingang der Person)
CREATE OR REPLACE FUNCTION ccm.collab_unsnooze() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  DELETE FROM ccm.collab_snoozes WHERE snoozed_until <= now();
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.collab_item_id_ok(text, text), ccm.collab_comment_guard(), ccm.collab_append_only(),
  ccm.collab_can_decide(text, uuid), ccm.collab_actor(text, uuid), ccm.collab_members(text),
  ccm.collab_user_names(text, uuid[]), ccm.collab_notify(text, uuid[], text, text, text, uuid, jsonb),
  ccm.collab_message_hash(text, uuid), ccm.collab_approval_rule(text, uuid, uuid),
  ccm.collab_approval_request(text, uuid, uuid, uuid, jsonb, bytea, inet, uuid, text, boolean), ccm.collab_approval_lock(text, uuid, uuid),
  ccm.collab_approval_execute(text, uuid, uuid, text, inet), ccm.collab_approval_reject(text, uuid, uuid, text, inet),
  ccm.collab_approval_withdraw(text, uuid, uuid, inet), ccm.collab_msg_changed(), ccm.collab_housekeeping(), ccm.collab_unsnooze() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.collab_item_id_ok(text, text) TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.collab_actor(text, uuid), ccm.collab_members(text), ccm.collab_user_names(text, uuid[]),
  ccm.collab_message_hash(text, uuid), ccm.collab_approval_rule(text, uuid, uuid),
  ccm.collab_approval_request(text, uuid, uuid, uuid, jsonb, bytea, inet, uuid, text, boolean),
  ccm.collab_approval_execute(text, uuid, uuid, text, inet), ccm.collab_approval_reject(text, uuid, uuid, text, inet),
  ccm.collab_approval_withdraw(text, uuid, uuid, inet) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.collab_housekeeping(), ccm.collab_unsnooze() TO ccm_worker;

GRANT SELECT, INSERT, UPDATE ON ccm.collab_settings TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.collab_items TO ccm_app;
GRANT SELECT, INSERT ON ccm.collab_comments, ccm.collab_comment_revisions, ccm.collab_activity TO ccm_app;
GRANT UPDATE (body_md, body_html, mentions, version, edited_at, deleted_at) ON ccm.collab_comments TO ccm_app;
GRANT SELECT, INSERT ON ccm.notifications TO ccm_app;
GRANT UPDATE (read_at) ON ccm.notifications TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.collab_drafts TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.collab_stars, ccm.collab_snoozes TO ccm_app;
GRANT UPDATE (snoozed_until) ON ccm.collab_snoozes TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.notification_prefs TO ccm_app;
GRANT SELECT ON ccm.approval_requests TO ccm_app;          -- schreiben nur über die Funktionen oben
GRANT USAGE ON SEQUENCE ccm.collab_activity_activity_id_seq, ccm.collab_comment_revisions_revision_id_seq TO ccm_app;
RESET ROLE;
