-- Posteingang (Resend Inbound). Nur für Mandanten mit inbox_enabled. Zuordnung über die Absenderdomain des Mandanten
-- (catch-all je Domain); eine Domain muss genau einem Mandanten gehören, sonst wird nichts gespeichert.
SET search_path = '';
SET ROLE ccm_owner;

CREATE TABLE IF NOT EXISTS ccm.conversations (
  conversation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  subject text NOT NULL DEFAULT '' CHECK (length(subject) <= 250),
  subject_key text NOT NULL DEFAULT '',          -- Betreff ohne Re:/Fwd:/AW:, klein
  folder text NOT NULL DEFAULT 'inbox' CHECK (folder IN ('inbox','archive','spam')),
  unread boolean NOT NULL DEFAULT true,
  participants text[] NOT NULL DEFAULT '{}',
  last_from text NOT NULL DEFAULT '',
  snippet text NOT NULL DEFAULT '' CHECK (length(snippet) <= 200),
  has_attachments boolean NOT NULL DEFAULT false,
  message_count int NOT NULL DEFAULT 0,
  last_message_at timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS conversations_list ON ccm.conversations(org_id, folder, last_message_at DESC, conversation_id DESC);
CREATE INDEX IF NOT EXISTS conversations_subject ON ccm.conversations(org_id, subject_key, last_message_at DESC);

CREATE TABLE IF NOT EXISTS ccm.inbound_messages (
  inbound_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  conversation_id uuid REFERENCES ccm.conversations(conversation_id),
  provider_email_id text NOT NULL CHECK (length(provider_email_id) <= 100),
  fetch_status text NOT NULL DEFAULT 'pending' CHECK (fetch_status IN ('pending','fetched','failed')),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  message_id_hdr text CHECK (length(message_id_hdr) <= 500),
  in_reply_to text CHECK (length(in_reply_to) <= 500),
  references_hdr text CHECK (length(references_hdr) <= 4000),
  from_email text NOT NULL CHECK (length(from_email) <= 254),
  from_name text CHECK (length(from_name) <= 200),
  to_addrs jsonb NOT NULL DEFAULT '[]', cc_addrs jsonb NOT NULL DEFAULT '[]',
  subject text NOT NULL DEFAULT '' CHECK (length(subject) <= 250),
  body_html text CHECK (length(body_html) <= 1000000),     -- bereinigt (nh3); Bilder erst auf Wunsch
  body_text text CHECK (length(body_text) <= 500000),
  auth jsonb,                                               -- {spf, dkim, dmarc}
  received_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, provider_email_id));
CREATE INDEX IF NOT EXISTS inbound_pending ON ccm.inbound_messages(next_attempt_at) WHERE fetch_status = 'pending';
CREATE INDEX IF NOT EXISTS inbound_conv ON ccm.inbound_messages(conversation_id, received_at);
CREATE INDEX IF NOT EXISTS inbound_msgid ON ccm.inbound_messages(org_id, message_id_hdr);

CREATE TABLE IF NOT EXISTS ccm.inbound_attachments (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  inbound_id uuid NOT NULL REFERENCES ccm.inbound_messages(inbound_id) ON DELETE CASCADE,
  attachment_id uuid NOT NULL REFERENCES ccm.attachments(attachment_id),
  position int NOT NULL DEFAULT 0,
  PRIMARY KEY (inbound_id, attachment_id));

-- Ausgehende Mails tragen Message-ID <ccm-{job_id}@domain>; Antworten finden über In-Reply-To/References den Job und damit die Unterhaltung.

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['conversations','inbound_messages','inbound_attachments'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- Webhook email.received: nur Metadaten. Legt je zuständigem Mandanten einen Eintrag 'pending' an; Inhalt holt der Worker.
-- -> Anzahl neu angelegter Einträge (0 = Doppel, kein Mandant oder Posteingang aus)
CREATE OR REPLACE FUNCTION ccm.inbound_receive(_email_id text, _to text[], _from_email text, _from_name text, _subject text,
                                               _received_at timestamptz)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := 0; r record;
BEGIN
  IF _email_id IS NULL OR length(_email_id) > 100 THEN RETURN 0; END IF;
  FOR r IN
    SELECT s.domain, min(s.org_id) AS org_id FROM ccm.sender_identities s
     WHERE s.domain = ANY(SELECT DISTINCT split_part(lower(x), '@', 2) FROM unnest(_to) x)
     GROUP BY s.domain HAVING count(DISTINCT s.org_id) = 1
  LOOP
    IF EXISTS (SELECT 1 FROM ccm.orgs o WHERE o.org_id = r.org_id AND o.inbox_enabled AND o.status IN ('onboarding','active')) THEN
      INSERT INTO ccm.inbound_messages(org_id, provider_email_id, from_email, from_name, subject, received_at)
      VALUES (r.org_id, _email_id, left(lower(coalesce(_from_email, '')), 254), left(_from_name, 200),
              left(regexp_replace(coalesce(_subject, ''), '[\r\n]+', ' ', 'g'), 250), coalesce(_received_at, now()))
      ON CONFLICT (org_id, provider_email_id) DO NOTHING;
      IF FOUND THEN
        n := n + 1;
        PERFORM ccm.log(r.org_id, NULL, 'system', 'inbound.received', 'inbound', _email_id, '{}'::jsonb, NULL);
      END IF;
    END IF;
  END LOOP;
  RETURN n;
END $f$;

CREATE OR REPLACE FUNCTION ccm.pending_inbound(_limit int)
RETURNS TABLE(inbound_id uuid, org_id text, provider_email_id text, attempts int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT inbound_id, org_id, provider_email_id, attempts FROM ccm.inbound_messages
   WHERE fetch_status = 'pending' AND next_attempt_at <= now() ORDER BY next_attempt_at LIMIT _limit $f$;

REVOKE ALL ON FUNCTION ccm.inbound_receive(text, text[], text, text, text, timestamptz), ccm.pending_inbound(int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.inbound_receive(text, text[], text, text, text, timestamptz) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.pending_inbound(int) TO ccm_worker;

-- Rechte: App liest, markiert gelesen/verschiebt; Worker schreibt Inhalte und Zuordnung
GRANT SELECT ON ccm.conversations, ccm.inbound_messages, ccm.inbound_attachments TO ccm_app;
GRANT UPDATE (folder, unread, last_message_at, message_count, snippet, last_from, participants) ON ccm.conversations TO ccm_app;
GRANT SELECT, INSERT, UPDATE ON ccm.conversations TO ccm_worker;
GRANT SELECT, UPDATE ON ccm.inbound_messages TO ccm_worker;
GRANT SELECT, INSERT ON ccm.inbound_attachments TO ccm_worker;
GRANT INSERT ON ccm.attachments TO ccm_worker;
GRANT UPDATE (conversation_id) ON ccm.messages TO ccm_worker;
RESET ROLE;
