-- Strang Veranstaltungen: Einladungen mit Zu-/Absagen (RSVP) und Erinnerungen.
--
-- Umfang bewusst schlank: Veranstaltung (Titel, Zeit, Ort/Online-Link, Kapazität, Rückmeldefrist, Begleitpersonen),
-- Eingeladene mit persönlichem Rückmeldelink, Einladungs-, Erinnerungs- und Absagemails, ICS-Anhang. Optionaler Verweis
-- auf externe Systeme nur als generisches jsonb (external_ref). Keine Tickets, Fotos oder Check-in.
--
-- Versand ausschließlich über den bestehenden Weg für reguläre Nachrichten (ENTWICKLUNG.md, Stufe 3):
--   eine Nachricht je Eingeladenem im Modus individual (classification regular, Erklärung „regulär“ durch den
--   verantwortlichen Benutzer) über ccm.enqueue_message – alle Limits, Sperrliste, Testmodus, Idempotenz bleiben wirksam.
--   ccm.event_mailings ist keine Versand-Warteschlange, sondern die Liste der beabsichtigten Mails (Idempotenzschlüssel
--   evinv:/evrem:/evcan:, Ergebnis, message_id). Der Worker (ccm/w_events.py) erzeugt daraus Nachrichten über den
--   SECURITY DEFINER-Wrapper ccm.event_process_mailing, der die Rechte des verantwortlichen Benutzers prüft.
--
-- Rückmeldetoken: token = HMAC-SHA256(CCM_UNSUB_KEY, 'ev:v1:<org>:<invitee>:<gen>') (ccm/w_events.py), in der DB nur SHA-256.
-- Der Link steht – wie jeder Mailinhalt – im Text der versendeten Nachricht (ccm.messages.body_html).
SET search_path = '';
SET ROLE ccm_owner;

-- ---------- Rechte ----------
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner',  ARRAY['events.read','events.write','events.send']),
  ('admin',  ARRAY['events.read','events.write','events.send']),
  ('sender', ARRAY['events.read','events.write','events.send']),
  ('viewer', ARRAY['events.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

-- ---------- Tarif-Funktion (Platzhalter bis 090_admin; dort CREATE OR REPLACE) ----------
DO $do$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_proc WHERE proname = 'org_feature' AND pronamespace = 'ccm'::regnamespace) THEN
    EXECUTE $e$CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean LANGUAGE sql STABLE
               SECURITY DEFINER SET search_path = '' AS 'SELECT true'$e$;
    EXECUTE 'REVOKE ALL ON FUNCTION ccm.org_feature(text, text) FROM PUBLIC';
    EXECUTE 'GRANT EXECUTE ON FUNCTION ccm.org_feature(text, text) TO ccm_app, ccm_worker';
  END IF;
END $do$;

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.events (
  event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200 AND title !~ '[\r\n]'),
  description_html text NOT NULL DEFAULT '' CHECK (length(description_html) <= 50000),     -- bereinigt (nh3)
  starts_at timestamptz NOT NULL,
  ends_at timestamptz NOT NULL,
  timezone text NOT NULL DEFAULT 'UTC'
    CHECK (length(timezone) <= 64 AND timezone ~ '^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$'),
  location text CHECK (length(location) <= 300),
  online_url text CHECK (length(online_url) <= 500 AND online_url ~ '^https://[^\s<>"\\]+$'),
  capacity int CHECK (capacity BETWEEN 1 AND 100000),                                    -- NULL = unbegrenzt
  rsvp_deadline timestamptz,                                                              -- NULL = bis Beginn
  allow_plus_ones int NOT NULL DEFAULT 0 CHECK (allow_plus_ones BETWEEN 0 AND 5),
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','published','cancelled')),
  external_ref jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(external_ref) = 'object' AND octet_length(external_ref::text) <= 2000),
  invitation_subject text NOT NULL DEFAULT '' CHECK (length(invitation_subject) <= 200 AND invitation_subject !~ '[\r\n]'),
  invitation_html text NOT NULL DEFAULT '' CHECK (length(invitation_html) <= 50000),      -- bereinigt; leer = Standardtext
  reminder_offsets int[] NOT NULL DEFAULT '{168,24}'                                      -- Stunden vor Beginn
    CHECK (cardinality(reminder_offsets) <= 5 AND 1 <= ALL (reminder_offsets) AND 2160 >= ALL (reminder_offsets)),
  reminder_include_tentative boolean NOT NULL DEFAULT false,
  reminder_user uuid,                                   -- verantwortlich für Erinnerungen (zuletzt veröffentlicht/eingestellt)
  cancel_reason text CHECK (length(cancel_reason) <= 500),
  version int NOT NULL DEFAULT 1,
  published_at timestamptz, cancelled_at timestamptz,
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (ends_at > starts_at AND ends_at <= starts_at + interval '31 days'),
  CHECK (rsvp_deadline IS NULL OR rsvp_deadline <= ends_at));
CREATE INDEX IF NOT EXISTS events_list ON ccm.events(org_id, starts_at DESC, event_id DESC);
CREATE INDEX IF NOT EXISTS events_upcoming ON ccm.events(starts_at) WHERE status = 'published';

-- Eingeladene. Kontakt gelöscht/vergessen -> Einladung samt Rückmeldung entfällt (ON DELETE CASCADE).
CREATE TABLE IF NOT EXISTS ccm.event_invitees (
  invitee_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  event_id uuid NOT NULL REFERENCES ccm.events(event_id) ON DELETE CASCADE,
  contact_id uuid REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  email_norm text NOT NULL CHECK (email_norm = lower(btrim(email_norm)) AND length(email_norm) BETWEEN 3 AND 254),
  name text CHECK (length(name) <= 170),
  token_hash bytea NOT NULL UNIQUE,                     -- SHA-256 des Rückmeldetokens
  token_gen int NOT NULL DEFAULT 1 CHECK (token_gen >= 1),
  status text NOT NULL DEFAULT 'invited' CHECK (status IN ('invited','accepted','declined','tentative','waitlist')),
  plus_ones int NOT NULL DEFAULT 0 CHECK (plus_ones BETWEEN 0 AND 5),
  comment text CHECK (length(comment) <= 500),
  responded_at timestamptz,
  response_by text CHECK (response_by IN ('guest','organiser')),
  invited_at timestamptz,                               -- letzte Einladungsmail eingereiht
  added_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (event_id, email_norm));
CREATE INDEX IF NOT EXISTS event_invitees_event ON ccm.event_invitees(event_id, status);
CREATE INDEX IF NOT EXISTS event_invitees_list ON ccm.event_invitees(event_id, created_at DESC, invitee_id DESC);
CREATE INDEX IF NOT EXISTS event_invitees_contact ON ccm.event_invitees(contact_id);

-- Versandaufträge (Bestätigung + Idempotency-Key wie bei Nachrichten/Kampagnen)
CREATE TABLE IF NOT EXISTS ccm.event_dispatches (
  dispatch_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  event_id uuid NOT NULL REFERENCES ccm.events(event_id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('invitation')),
  idempotency_key uuid NOT NULL,
  fingerprint bytea NOT NULL,
  recipient_count int NOT NULL,
  created_by uuid NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, idempotency_key));

-- Beabsichtigte Mails je Eingeladenem (keine eigene Warteschlange: Versand über ccm.enqueue_message)
CREATE TABLE IF NOT EXISTS ccm.event_mailings (
  mailing_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  event_id uuid NOT NULL REFERENCES ccm.events(event_id) ON DELETE CASCADE,
  invitee_id uuid NOT NULL REFERENCES ccm.event_invitees(invitee_id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('invitation','reminder','cancellation')),
  idem_key text NOT NULL CHECK (length(idem_key) <= 200),   -- evinv:<event>:<invitee>:<dispatch> | evrem:<event>:<offset>:<invitee> | evcan:<event>:<invitee>
  dispatch_id uuid REFERENCES ccm.event_dispatches(dispatch_id) ON DELETE SET NULL,
  offset_hours int,
  created_by uuid NOT NULL,                              -- verantwortlicher Benutzer (Rechteprüfung beim Einreihen)
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','queued','skipped','failed')),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  message_id uuid,
  last_error text CHECK (length(last_error) <= 100),
  created_at timestamptz NOT NULL DEFAULT now(), done_at timestamptz,
  UNIQUE (org_id, idem_key));
CREATE INDEX IF NOT EXISTS event_mailings_due ON ccm.event_mailings(next_attempt_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS event_mailings_event ON ccm.event_mailings(event_id, kind, status);
CREATE INDEX IF NOT EXISTS event_mailings_invitee ON ccm.event_mailings(invitee_id);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['events','event_invitees','event_dispatches','event_mailings'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

GRANT SELECT, INSERT, DELETE ON ccm.events TO ccm_app;
-- status, published_at, cancelled_at, cancel_reason nur über Funktionen
GRANT UPDATE (title, description_html, starts_at, ends_at, timezone, location, online_url, capacity, rsvp_deadline, allow_plus_ones,
              external_ref, invitation_subject, invitation_html, reminder_offsets, reminder_include_tentative, reminder_user,
              version, updated_at) ON ccm.events TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.event_invitees TO ccm_app;
GRANT UPDATE (name, updated_at) ON ccm.event_invitees TO ccm_app;   -- Rückmeldungen nur über Funktionen (Kapazität, Protokoll)
GRANT SELECT ON ccm.event_dispatches, ccm.event_mailings TO ccm_app;
GRANT SELECT ON ccm.events, ccm.event_invitees, ccm.event_mailings TO ccm_worker;

-- =====================================================================================================
-- Hilfen
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.event_has_perm(_org text, _user uuid, _perm text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.memberships m JOIN ccm.users u USING (user_id)
                   JOIN ccm.role_permissions p ON p.role = m.role AND p.permission = _perm
                  WHERE m.org_id = _org AND m.user_id = _user AND m.status = 'active' AND u.status = 'active') $f$;

-- Grund, warum ein Kontakt keine Veranstaltungsmail erhalten kann (NULL = zustellbar). Gleiche Regeln wie ccm.enqueue_message.
CREATE OR REPLACE FUNCTION ccm.event_recipient_block(_org text, _contact uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT CASE
    WHEN k.contact_id IS NULL THEN 'no_contact'
    WHEN k.relationship IS NULL THEN 'relationship_missing'
    WHEN EXISTS (SELECT 1 FROM ccm.suppressions s
                  WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, k.email_norm) AND s.scope = 'all') THEN 'suppressed'
    WHEN o.sending_mode = 'internal_only'
     AND NOT EXISTS (SELECT 1 FROM ccm.test_recipients t WHERE t.org_id = _org AND t.email_norm = k.email_norm) THEN 'not_test_recipient'
    ELSE NULL END
    FROM ccm.orgs o LEFT JOIN ccm.contacts k ON k.org_id = o.org_id AND k.contact_id = _contact
   WHERE o.org_id = _org $f$;

-- Einladung: wer würde jetzt eine Mail bekommen? reason = 'ok' oder Grund des Auslassens.
CREATE OR REPLACE FUNCTION ccm.event_invite_candidates(_org text, _event uuid, _resend boolean)
RETURNS TABLE(invitee_id uuid, reason text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT i.invitee_id, CASE
      WHEN i.status <> 'invited' THEN 'responded'
      WHEN EXISTS (SELECT 1 FROM ccm.event_mailings x
                    WHERE x.invitee_id = i.invitee_id AND x.kind = 'invitation' AND x.status = 'pending') THEN 'pending'
      WHEN i.invited_at IS NOT NULL AND NOT coalesce(_resend, false) THEN 'already_invited'
      ELSE coalesce(ccm.event_recipient_block(_org, i.contact_id), 'ok') END
    FROM ccm.event_invitees i
   WHERE i.org_id = _org AND i.event_id = _event AND ccm.org_guard(_org) $f$;

CREATE OR REPLACE FUNCTION ccm.event_invite_check(_org text, _event uuid, _resend boolean) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'recipient_count', coalesce(sum(n) FILTER (WHERE reason = 'ok'), 0),
    'skipped', coalesce(jsonb_object_agg(reason, n) FILTER (WHERE reason <> 'ok'), '{}'::jsonb),
    'sending_mode', (SELECT sending_mode FROM ccm.orgs WHERE org_id = _org))
    FROM (SELECT reason, count(*) AS n FROM ccm.event_invite_candidates(_org, _event, _resend) GROUP BY reason) x $f$;

-- Versandvoraussetzungen der Organisation (gleiche Fehlercodes wie ccm.enqueue_message)
CREATE OR REPLACE FUNCTION ccm.event_org_ready(_org text) RETURNS void
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs; l ccm.org_limits;
BEGIN
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _org;
  SELECT * INTO l FROM ccm.org_limits WHERE org_id = _org;
  IF o.org_id IS NULL OR l.org_id IS NULL THEN PERFORM ccm.fail('not_found'); END IF;
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN PERFORM ccm.fail('org_paused'); END IF;
  IF o.sending_mode = 'locked' THEN PERFORM ccm.fail('sending_locked'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities WHERE org_id = _org AND is_default AND domain_status = 'verified'
                    AND api_key_enc IS NOT NULL) THEN
    PERFORM ccm.fail('sending_locked', '{"reason":"sender_missing"}');
  END IF;
END $f$;

-- =====================================================================================================
-- Organisator: veröffentlichen, absagen, Einladungen senden, Rückmeldung bearbeiten
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.event_publish(_org text, _user uuid, _event uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE e ccm.events;
BEGIN
  IF NOT ccm.org_guard(_org) OR NOT ccm.event_has_perm(_org, _user, 'events.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.org_feature(_org, 'events') THEN PERFORM ccm.fail('feature_disabled'); END IF;
  SELECT * INTO e FROM ccm.events WHERE org_id = _org AND event_id = _event FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF e.status = 'published' THEN RETURN jsonb_build_object('status', 'published', 'replay', true); END IF;
  IF e.status <> 'draft' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', e.status)); END IF;
  IF e.starts_at <= now() THEN PERFORM ccm.fail('invalid_state', '{"reason":"event_in_past"}'); END IF;
  UPDATE ccm.events SET status = 'published', published_at = now(), updated_at = now(),
         reminder_user = CASE WHEN ccm.event_has_perm(_org, _user, 'events.send') THEN _user ELSE reminder_user END
   WHERE event_id = _event;
  PERFORM ccm.log(_org, _user, NULL, 'event.published', 'event', _event::text, '{}'::jsonb, _ip);
  RETURN jsonb_build_object('status', 'published', 'replay', false);
END $f$;

CREATE OR REPLACE FUNCTION ccm.event_send_invitations(_org text, _user uuid, _event uuid, _idem uuid, _count int, _resend boolean,
                                                      _fingerprint bytea, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.event_dispatches; e ccm.events; chk jsonb; n int; did uuid;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  PERFORM 1 FROM ccm.org_limits WHERE org_id = _org FOR UPDATE;          -- serialisiert je Mandant (wie enqueue_message)
  SELECT * INTO d FROM ccm.event_dispatches WHERE org_id = _org AND idempotency_key = _idem;
  IF FOUND THEN
    IF d.event_id = _event AND d.fingerprint = _fingerprint THEN
      RETURN jsonb_build_object('replay', true, 'dispatch_id', d.dispatch_id, 'recipient_count', d.recipient_count);
    END IF;
    PERFORM ccm.fail('idempotency_key_reused');
  END IF;
  IF NOT ccm.event_has_perm(_org, _user, 'events.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT ccm.org_feature(_org, 'events') THEN PERFORM ccm.fail('feature_disabled'); END IF;
  SELECT * INTO e FROM ccm.events WHERE org_id = _org AND event_id = _event FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF e.status <> 'published' THEN PERFORM ccm.fail('invalid_state', jsonb_build_object('status', e.status)); END IF;
  IF e.starts_at <= now() THEN PERFORM ccm.fail('invalid_state', '{"reason":"event_started"}'); END IF;
  PERFORM ccm.event_org_ready(_org);
  chk := ccm.event_invite_check(_org, _event, _resend);
  n := (chk->>'recipient_count')::int;
  IF n = 0 THEN
    PERFORM ccm.fail('send_blocked', jsonb_build_object('blockers', jsonb_build_array(jsonb_build_object('code', 'no_recipients')),
                                                        'skipped', chk->'skipped'));
  END IF;
  IF n <> _count THEN PERFORM ccm.fail('confirm_mismatch', jsonb_build_object('recipient_count', n)); END IF;
  INSERT INTO ccm.event_dispatches(org_id, event_id, kind, idempotency_key, fingerprint, recipient_count, created_by)
  VALUES (_org, _event, 'invitation', _idem, _fingerprint, n, _user) RETURNING dispatch_id INTO did;
  INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, dispatch_id, created_by)
  SELECT _org, _event, c.invitee_id, 'invitation', 'evinv:' || _event || ':' || c.invitee_id || ':' || did, did, _user
    FROM ccm.event_invite_candidates(_org, _event, _resend) c WHERE c.reason = 'ok';
  PERFORM ccm.log(_org, _user, NULL, 'event.invitations_requested', 'event', _event::text,
                  jsonb_build_object('recipients', n, 'resend', coalesce(_resend, false), 'skipped', chk->'skipped'), _ip);
  RETURN jsonb_build_object('replay', false, 'dispatch_id', did, 'recipient_count', n, 'skipped', chk->'skipped');
END $f$;

CREATE OR REPLACE FUNCTION ccm.event_cancel(_org text, _user uuid, _event uuid, _notify boolean, _reason text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE e ccm.events; n int := 0; mg record; stopped int := 0;
BEGIN
  IF NOT ccm.org_guard(_org) OR NOT ccm.event_has_perm(_org, _user, 'events.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _notify AND NOT ccm.event_has_perm(_org, _user, 'events.send') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO e FROM ccm.events WHERE org_id = _org AND event_id = _event FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF e.status = 'cancelled' THEN
    RETURN jsonb_build_object('status', 'cancelled', 'replay', true,
                              'notified', (SELECT count(*) FROM ccm.event_mailings WHERE event_id = _event AND kind = 'cancellation'));
  END IF;
  IF _notify AND e.status = 'published' THEN
    IF NOT ccm.org_feature(_org, 'events') THEN PERFORM ccm.fail('feature_disabled'); END IF;
    PERFORM ccm.event_org_ready(_org);
  END IF;
  UPDATE ccm.events SET status = 'cancelled', cancelled_at = now(), cancel_reason = nullif(btrim(left(_reason, 500)), ''),
         version = version + 1, updated_at = now() WHERE event_id = _event;
  -- offene Einladungen/Erinnerungen nicht mehr senden
  UPDATE ccm.event_mailings SET status = 'skipped', last_error = 'event_cancelled', done_at = now()
   WHERE event_id = _event AND status = 'pending' AND kind <> 'cancellation';
  FOR mg IN SELECT x.message_id FROM ccm.event_mailings x JOIN ccm.messages m ON m.message_id = x.message_id
             WHERE x.event_id = _event AND x.status = 'queued' AND x.kind <> 'cancellation' AND m.state = 'queued' LOOP
    IF ccm.event_has_perm(_org, _user, 'messages.send') THEN
      stopped := stopped + ccm.cancel_message(_org, _user, mg.message_id);
    END IF;
  END LOOP;
  IF _notify AND e.status = 'published' THEN
    INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, created_by)
    SELECT _org, _event, i.invitee_id, 'cancellation', 'evcan:' || _event || ':' || i.invitee_id, _user
      FROM ccm.event_invitees i
     WHERE i.event_id = _event AND i.org_id = _org AND i.status IN ('accepted','tentative')
       AND ccm.event_recipient_block(_org, i.contact_id) IS NULL
    ON CONFLICT (org_id, idem_key) DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT;
  END IF;
  PERFORM ccm.log(_org, _user, NULL, 'event.cancelled', 'event', _event::text,
                  jsonb_build_object('notify', coalesce(_notify, false), 'notified', n, 'stopped_jobs', stopped), _ip);
  RETURN jsonb_build_object('status', 'cancelled', 'replay', false, 'notified', n, 'stopped_jobs', stopped);
END $f$;

-- Kern der Rückmeldung. _source 'guest': Kapazität -> Warteliste; 'organiser': alles erlaubt (bewusste Übersteuerung).
CREATE OR REPLACE FUNCTION ccm.event_rsvp_apply(_org text, _invitee uuid, _status text, _plus int, _comment text, _source text,
                                                _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE i ccm.event_invitees; e ccm.events; st text := _status; used int; c text := nullif(btrim(coalesce(_comment, '')), '');
BEGIN
  SELECT * INTO i FROM ccm.event_invitees WHERE org_id = _org AND invitee_id = _invitee;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  SELECT * INTO e FROM ccm.events WHERE event_id = i.event_id FOR UPDATE;     -- serialisiert Kapazität je Veranstaltung
  SELECT * INTO i FROM ccm.event_invitees WHERE invitee_id = _invitee FOR UPDATE;
  IF _source = 'guest' AND st NOT IN ('accepted','declined','tentative') OR
     _source = 'organiser' AND st NOT IN ('invited','accepted','declined','tentative','waitlist') THEN
    PERFORM ccm.fail('invalid', '{"fields":{"status":"invalid"}}');
  END IF;
  IF _plus IS NULL OR _plus < 0 OR _plus > e.allow_plus_ones THEN PERFORM ccm.fail('invalid', '{"fields":{"plus_ones":"invalid"}}'); END IF;
  IF length(c) > 500 THEN PERFORM ccm.fail('invalid', '{"fields":{"comment":"too_long"}}'); END IF;
  IF st IN ('declined','invited') THEN _plus := 0; END IF;
  IF _source = 'guest' AND st = 'accepted' AND e.capacity IS NOT NULL THEN
    SELECT coalesce(sum(1 + plus_ones), 0) INTO used FROM ccm.event_invitees
     WHERE event_id = e.event_id AND status = 'accepted' AND invitee_id <> _invitee;
    IF used + 1 + _plus > e.capacity THEN st := 'waitlist'; END IF;
  END IF;
  IF i.status = st AND i.plus_ones = _plus AND i.comment IS NOT DISTINCT FROM c THEN
    RETURN jsonb_build_object('result', 'unchanged', 'status', st, 'plus_ones', _plus);
  END IF;
  UPDATE ccm.event_invitees SET status = st, plus_ones = _plus, comment = c, updated_at = now(),
         responded_at = CASE WHEN st = 'invited' THEN NULL ELSE now() END,
         response_by = CASE WHEN st = 'invited' THEN NULL ELSE _source END
   WHERE invitee_id = _invitee;
  PERFORM ccm.log(_org, _user, CASE WHEN _source = 'guest' THEN 'guest' END,
                  CASE WHEN _source = 'guest' THEN 'event.rsvp' ELSE 'event.response_edited' END, 'event_invitee', _invitee::text,
                  jsonb_build_object('event', e.event_id, 'from', i.status, 'to', st, 'plus_ones', _plus), _ip);
  RETURN jsonb_build_object('result', 'changed', 'status', st, 'plus_ones', _plus);
END $f$;

CREATE OR REPLACE FUNCTION ccm.event_response_edit(_org text, _user uuid, _event uuid, _invitee uuid, _status text, _plus int,
                                                   _comment text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF NOT ccm.org_guard(_org) OR NOT ccm.event_has_perm(_org, _user, 'events.write') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.event_invitees WHERE org_id = _org AND event_id = _event AND invitee_id = _invitee) THEN
    PERFORM ccm.fail('not_found');
  END IF;
  RETURN ccm.event_rsvp_apply(_org, _invitee, _status, _plus, _comment, 'organiser', _user, _ip);
END $f$;

-- =====================================================================================================
-- Öffentliche Rückmeldeseite (/e/{org}/{token}). Berechtigung ist allein das Token (Hash).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.event_rsvp_view(_org text, _token_hash bytea)
RETURNS TABLE(invitee_id uuid, event_id uuid, name text, status text, plus_ones int, comment text, responded_at timestamptz,
              contact_locale text, title text, description_html text, starts_at timestamptz, ends_at timestamptz,
              starts_local timestamp, ends_local timestamp, deadline_local timestamp, timezone text, location text,
              online_url text, rsvp_deadline timestamptz, allow_plus_ones int, event_status text, cancel_reason text,
              open boolean, version int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT i.invitee_id, e.event_id, i.name, i.status, i.plus_ones, i.comment, i.responded_at,
         (SELECT k.locale FROM ccm.contacts k WHERE k.contact_id = i.contact_id),
         e.title, e.description_html, e.starts_at, e.ends_at,
         e.starts_at AT TIME ZONE e.timezone, e.ends_at AT TIME ZONE e.timezone,
         coalesce(e.rsvp_deadline, e.starts_at) AT TIME ZONE e.timezone, e.timezone, e.location, e.online_url,
         e.rsvp_deadline, e.allow_plus_ones, e.status, e.cancel_reason,
         e.status = 'published' AND coalesce(e.rsvp_deadline, e.starts_at) > now(), e.version
    FROM ccm.event_invitees i JOIN ccm.events e ON e.event_id = i.event_id
    JOIN ccm.orgs o ON o.org_id = i.org_id AND o.status <> 'ended'
   WHERE i.org_id = _org AND i.token_hash = _token_hash AND e.status <> 'draft' AND ccm.org_guard(_org) $f$;

-- -> {result: changed|unchanged|closed|deadline_passed|not_found, status}
CREATE OR REPLACE FUNCTION ccm.event_rsvp_set(_org text, _token_hash bytea, _status text, _plus int, _comment text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE v record;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO v FROM ccm.event_rsvp_view(_org, _token_hash);
  IF NOT FOUND THEN RETURN jsonb_build_object('result', 'not_found'); END IF;
  IF v.event_status <> 'published' THEN RETURN jsonb_build_object('result', 'closed', 'status', v.status); END IF;
  IF coalesce(v.rsvp_deadline, v.starts_at) <= now() THEN RETURN jsonb_build_object('result', 'deadline_passed', 'status', v.status); END IF;
  RETURN ccm.event_rsvp_apply(_org, v.invitee_id, _status, _plus, _comment, 'guest', NULL, _ip);
END $f$;

-- =====================================================================================================
-- Worker: Erinnerungen planen, beabsichtigte Mails über ccm.enqueue_message einreihen
-- =====================================================================================================
-- Fällige Erinnerungen anlegen (idempotent über evrem:<event>:<offset>:<invitee>). Fenster 6 h nach dem Zeitpunkt,
-- damit ein kurzer Worker-Ausfall nichts verliert, aber keine verspäteten Erinnerungen kurz vor Beginn nachkommen.
-- Wer erst nach dem Erinnerungszeitpunkt zugesagt hat, bekommt diese Erinnerung nicht.
CREATE OR REPLACE FUNCTION ccm.event_schedule_reminders() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, offset_hours, created_by)
  SELECT e.org_id, e.event_id, i.invitee_id, 'reminder', 'evrem:' || e.event_id || ':' || h.o || ':' || i.invitee_id, h.o, e.reminder_user
    FROM ccm.events e CROSS JOIN LATERAL unnest(e.reminder_offsets) h(o)
    JOIN ccm.event_invitees i ON i.event_id = e.event_id
   WHERE e.status = 'published' AND e.reminder_user IS NOT NULL AND e.starts_at > now()
     AND now() >= e.starts_at - make_interval(hours => h.o)
     AND now() < e.starts_at - make_interval(hours => h.o) + interval '6 hours'
     AND (i.status = 'accepted' OR (i.status = 'tentative' AND e.reminder_include_tentative))
     AND i.responded_at < e.starts_at - make_interval(hours => h.o)
     AND i.contact_id IS NOT NULL
  ON CONFLICT (org_id, idem_key) DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  -- Aufgeben: über 24 h nicht einreihbar (z. B. dauerhaft gesperrt/pausiert)
  UPDATE ccm.event_mailings SET status = 'failed', last_error = coalesce(last_error, 'expired'), done_at = now()
   WHERE status = 'pending' AND created_at < now() - interval '24 hours';
  RETURN n;
END $f$;

CREATE OR REPLACE FUNCTION ccm.event_due_mailings(_limit int)
RETURNS TABLE(mailing_id uuid, org_id text, kind text) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT m.mailing_id, m.org_id, m.kind FROM ccm.event_mailings m
   WHERE m.status = 'pending' AND m.next_attempt_at <= now()
   ORDER BY m.next_attempt_at LIMIT least(greatest(_limit, 1), 100) $f$;

CREATE OR REPLACE FUNCTION ccm.event_mailing_done(_mailing uuid, _status text, _error text) RETURNS text
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  -- _status 'pending' = später erneut (z. B. unerwarteter Fehler im Worker), sonst endgültig
  UPDATE ccm.event_mailings SET status = _status, last_error = left(_error, 100), attempts = attempts + 1,
         done_at = CASE WHEN _status = 'pending' THEN NULL ELSE now() END,
         next_attempt_at = CASE WHEN _status = 'pending' THEN now() + interval '15 minutes' ELSE next_attempt_at END
   WHERE mailing_id = _mailing AND status = 'pending' AND _status IN ('pending','skipped','failed') RETURNING status $f$;

-- Wrapper: eine Nachricht (individual, regular) je Eingeladenem mit ICS-Anhang über ccm.enqueue_message einreihen.
-- Betreff/Text rendert der Worker (Sprache, persönliche Links). Rechte: events.send des verantwortlichen Benutzers und
-- – in ccm.enqueue_message – messages.send/messages.send_individual. Ergebnis: queued | retry | skipped:<grund> | failed:<grund>
CREATE OR REPLACE FUNCTION ccm.event_process_mailing(_mailing uuid, _subject text, _body_html text, _ics bytea, _ics_name text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE mg ccm.event_mailings; e ccm.events; i ccm.event_invitees; blk text; mid uuid; aid uuid; r jsonb;
        msg text; det text; code text; dj jsonb; retry_at timestamptz;
BEGIN
  SELECT * INTO mg FROM ccm.event_mailings WHERE mailing_id = _mailing FOR UPDATE;
  IF NOT FOUND OR mg.status <> 'pending' THEN RETURN 'noop'; END IF;
  SELECT * INTO e FROM ccm.events WHERE event_id = mg.event_id;
  SELECT * INTO i FROM ccm.event_invitees WHERE invitee_id = mg.invitee_id;
  -- Stimmt der Anlass noch?
  blk := CASE
    WHEN mg.kind = 'invitation' AND e.status <> 'published' THEN 'event_' || e.status
    WHEN mg.kind = 'invitation' AND i.status <> 'invited' THEN 'responded'
    WHEN mg.kind = 'reminder' AND e.status <> 'published' THEN 'event_' || e.status
    WHEN mg.kind = 'reminder' AND NOT (i.status = 'accepted' OR (i.status = 'tentative' AND e.reminder_include_tentative)) THEN 'not_attending'
    WHEN mg.kind = 'cancellation' AND e.status <> 'cancelled' THEN 'event_' || e.status
    WHEN mg.kind <> 'cancellation' AND e.starts_at <= now() THEN 'event_started'
    WHEN NOT ccm.org_feature(mg.org_id, 'events') THEN 'feature_disabled'
    WHEN NOT ccm.event_has_perm(mg.org_id, mg.created_by, 'events.send') THEN 'forbidden'
    ELSE ccm.event_recipient_block(mg.org_id, i.contact_id) END;
  IF blk IS NOT NULL THEN
    UPDATE ccm.event_mailings SET status = 'skipped', last_error = blk, done_at = now() WHERE mailing_id = _mailing;
    RETURN 'skipped:' || blk;
  END IF;
  BEGIN
    INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, declared_by, declared_at,
                             subject, body_html, recipient_contact_ids)
    VALUES (mg.org_id, mg.created_by, 'individual', 'regular', true, mg.created_by, now(), _subject, _body_html, ARRAY[i.contact_id])
    RETURNING message_id INTO mid;
    IF _ics IS NOT NULL THEN
      -- serverseitig erzeugt (kein Upload): ohne Virenprüfung als 'clean' markiert, scan_detail dokumentiert die Herkunft
      INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, scan_status, scan_detail,
                                  scanned_at, data)
      VALUES (mg.org_id, 'out', mg.created_by, coalesce(nullif(_ics_name, ''), 'event.ics'), 'text/calendar', octet_length(_ics),
              public.digest(_ics, 'sha256'), 'clean', 'generated:ics', now(), _ics)
      RETURNING attachment_id INTO aid;
      INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (mg.org_id, mid, aid, 0);
    END IF;
    r := ccm.enqueue_message(mg.org_id, mg.created_by, mid, md5(mg.org_id || ':' || mg.idem_key)::uuid, 1, 1, 'regular',
                             public.digest(mg.idem_key, 'sha256'), NULL);
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS msg = MESSAGE_TEXT, det = PG_EXCEPTION_DETAIL;
    code := CASE WHEN msg LIKE 'ccm:%' THEN substr(msg, 5) ELSE 'internal' END;
    BEGIN dj := nullif(det, '')::jsonb; EXCEPTION WHEN OTHERS THEN dj := NULL; END;
    IF code IN ('limit_reached','org_paused','sending_locked') THEN
      retry_at := CASE WHEN code = 'limit_reached' AND (dj->>'resets_at') IS NOT NULL
                       THEN least(greatest((dj->>'resets_at')::timestamptz, now() + interval '1 minute'), now() + interval '6 hours')
                       ELSE now() + interval '15 minutes' END;
      UPDATE ccm.event_mailings SET attempts = attempts + 1, next_attempt_at = retry_at,
             last_error = left(code || coalesce(':' || (dj->>'limit'), ''), 100) WHERE mailing_id = _mailing;
      RETURN 'retry';
    END IF;
    code := code || coalesce(':' || (dj->'blockers'->0->>'code'), '');
    UPDATE ccm.event_mailings SET status = 'failed', attempts = attempts + 1, last_error = left(code, 100), done_at = now()
     WHERE mailing_id = _mailing;
    RETURN 'failed:' || code;
  END;
  UPDATE ccm.event_mailings SET status = 'queued', attempts = attempts + 1, message_id = mid, last_error = NULL, done_at = now()
   WHERE mailing_id = _mailing;
  IF mg.kind = 'invitation' THEN
    UPDATE ccm.event_invitees SET invited_at = now(), updated_at = now() WHERE invitee_id = i.invitee_id;
  END IF;
  RETURN 'queued';
END $f$;

-- Kennzahlen einer Veranstaltung (Board und Statistik)
CREATE OR REPLACE FUNCTION ccm.event_stats(_org text, _event uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT jsonb_build_object(
    'invitees', (SELECT count(*) FROM ccm.event_invitees WHERE event_id = _event),
    'by_status', (SELECT coalesce(jsonb_object_agg(status, n), '{}'::jsonb)
                    FROM (SELECT status, count(*) AS n FROM ccm.event_invitees WHERE event_id = _event GROUP BY status) s),
    'seats_taken', (SELECT coalesce(sum(1 + plus_ones), 0) FROM ccm.event_invitees WHERE event_id = _event AND status = 'accepted'),
    'plus_ones', (SELECT coalesce(sum(plus_ones), 0) FROM ccm.event_invitees WHERE event_id = _event AND status = 'accepted'),
    'not_yet_invited', (SELECT count(*) FROM ccm.event_invitees WHERE event_id = _event AND invited_at IS NULL),
    'mailings', (SELECT coalesce(jsonb_object_agg(kind, st), '{}'::jsonb) FROM (
                   SELECT kind, jsonb_object_agg(status, n) AS st FROM (
                     SELECT kind, status, count(*) AS n FROM ccm.event_mailings WHERE event_id = _event GROUP BY kind, status) a
                   GROUP BY kind) b))
   WHERE ccm.org_guard(_org) AND EXISTS (SELECT 1 FROM ccm.events WHERE org_id = _org AND event_id = _event) $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.event_has_perm(text, uuid, text), ccm.event_recipient_block(text, uuid),
  ccm.event_invite_candidates(text, uuid, boolean), ccm.event_invite_check(text, uuid, boolean), ccm.event_org_ready(text),
  ccm.event_publish(text, uuid, uuid, inet), ccm.event_send_invitations(text, uuid, uuid, uuid, int, boolean, bytea, inet),
  ccm.event_cancel(text, uuid, uuid, boolean, text, inet),
  ccm.event_rsvp_apply(text, uuid, text, int, text, text, uuid, inet),
  ccm.event_response_edit(text, uuid, uuid, uuid, text, int, text, inet), ccm.event_rsvp_view(text, bytea),
  ccm.event_rsvp_set(text, bytea, text, int, text, inet), ccm.event_schedule_reminders(), ccm.event_due_mailings(int),
  ccm.event_mailing_done(uuid, text, text), ccm.event_process_mailing(uuid, text, text, bytea, text), ccm.event_stats(text, uuid)
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.event_invite_check(text, uuid, boolean), ccm.event_publish(text, uuid, uuid, inet),
  ccm.event_send_invitations(text, uuid, uuid, uuid, int, boolean, bytea, inet), ccm.event_cancel(text, uuid, uuid, boolean, text, inet),
  ccm.event_response_edit(text, uuid, uuid, uuid, text, int, text, inet), ccm.event_rsvp_view(text, bytea),
  ccm.event_rsvp_set(text, bytea, text, int, text, inet), ccm.event_stats(text, uuid)
  TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.event_schedule_reminders(), ccm.event_due_mailings(int), ccm.event_mailing_done(uuid, text, text),
  ccm.event_process_mailing(uuid, text, text, bytea, text)
  TO ccm_worker;
RESET ROLE;
