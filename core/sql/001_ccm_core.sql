-- RyhCC Mail – Kern-Schema (Mandanten, Identität, Kontakte, Nachrichten, Versandjobs, Zustellung, Verbrauch, Protokoll)
--
-- Mandantentrennung in zwei Schichten:
--   1. Die API nimmt die org_id nur aus der Sitzung und setzt sie je Transaktion: SET LOCAL ccm.org_id = '<org>'.
--   2. Row-Level-Security (FORCE) auf jeder Mandantentabelle: ohne passende ccm.org_id sieht ccm_app keine Zeile.
-- Mandantenübergreifende Systemvorgänge (Anmeldung, Sitzungen, Job-Vergabe, Webhooks, Limits) nur über
-- SECURITY DEFINER-Funktionen mit search_path ''. ccm_app/ccm_worker sind nie Eigentümer und haben kein BYPASSRLS.
--
-- Rollen (angelegt von deploy/postgres/initdb.sh): ccm_owner (NOLOGIN, Eigentümer), ccm_app (API), ccm_worker (Versand).

CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE SCHEMA IF NOT EXISTS ccm AUTHORIZATION ccm_owner;
SET search_path = '';
SET ROLE ccm_owner;

-- ---------- Kontext ----------
CREATE OR REPLACE FUNCTION ccm.current_org() RETURNS text LANGUAGE sql STABLE AS $f$
  SELECT nullif(current_setting('ccm.org_id', true), '') $f$;

-- ---------- Tarife (Grundlage für RyhPay; im Pilot nur 'pilot') ----------
CREATE TABLE IF NOT EXISTS ccm.plans (
  plan_id text PRIMARY KEY CHECK (plan_id ~ '^[a-z][a-z0-9_-]{1,39}$'),
  name text NOT NULL,
  monthly_cap int NOT NULL CHECK (monthly_cap >= 0),
  features jsonb NOT NULL DEFAULT '{}'::jsonb,
  external_ref text,                       -- später: Tarif-ID in RyhPay
  created_at timestamptz NOT NULL DEFAULT now());
INSERT INTO ccm.plans(plan_id, name, monthly_cap, features)
VALUES ('pilot', 'Pilot', 20000, '{"inbox": true, "attachments": true, "contacts_import": true}')
ON CONFLICT DO NOTHING;

-- ---------- Organisationen (Mandanten) ----------
CREATE TABLE IF NOT EXISTS ccm.orgs (
  org_id text PRIMARY KEY CHECK (org_id ~ '^[a-z0-9][a-z0-9-]{1,39}$'),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 2 AND 120),
  display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 80),
  status text NOT NULL DEFAULT 'onboarding' CHECK (status IN ('onboarding','active','paused','ended')),
  -- locked: kein Versand; internal_only: nur an ccm.test_recipients; live: extern (erst nach AVV + Freigabe Betreiber)
  sending_mode text NOT NULL DEFAULT 'locked' CHECK (sending_mode IN ('locked','internal_only','live')),
  marketing_enabled boolean NOT NULL DEFAULT false,   -- bleibt false, bis Einwilligung/Abmeldung/Sperrliste produktiv sind
  inbox_enabled boolean NOT NULL DEFAULT false,
  default_locale text NOT NULL DEFAULT 'en' CHECK (default_locale IN ('en','vi')),
  primary_color text NOT NULL DEFAULT '#0a7fd6' CHECK (primary_color ~ '^#[0-9a-fA-F]{6}$'),
  logo_png bytea CHECK (octet_length(logo_png) <= 524288),
  footer_text text CHECK (length(footer_text) <= 1000),
  legal_name text CHECK (length(legal_name) <= 200),
  legal_address text CHECK (length(legal_address) <= 500),
  identity_org_id text UNIQUE,             -- Organisation in Ryh Identity (Zitadel)
  plan_id text NOT NULL DEFAULT 'pilot' REFERENCES ccm.plans(plan_id),
  billing_ref text,                         -- später: Kunde in RyhPay
  live_approved_by text, live_approved_at timestamptz,   -- Betreiberfreigabe für sending_mode = live
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (sending_mode <> 'live' OR (live_approved_by IS NOT NULL AND live_approved_at IS NOT NULL)));

-- Limits je Organisation. Wirksam ist immer das kleinste aus Vertrag, Aufwärmstufe und Tarif.
CREATE TABLE IF NOT EXISTS ccm.warmup_stages (
  stage int PRIMARY KEY CHECK (stage >= 1),
  daily_cap int NOT NULL CHECK (daily_cap > 0),
  hourly_cap int CHECK (hourly_cap > 0));
-- Resend-Empfehlung für neue Domains (docs/knowledge-base/warming-up, Stand 12/2026); danach eigene Stufen.
INSERT INTO ccm.warmup_stages(stage, daily_cap, hourly_cap) VALUES
  (1, 150, 40), (2, 250, 60), (3, 400, 80), (4, 700, 50), (5, 1000, 75), (6, 1500, 100), (7, 2000, 150),
  (8, 3000, 300), (9, 5000, 500), (10, 7500, 1000)
ON CONFLICT DO NOTHING;
-- Hinweis: Stufen 1–3 nennt Resend ohne Stundenwert; 40/60/80 je Stunde verteilen den Tag auf mindestens 4 Stunden.

CREATE TABLE IF NOT EXISTS ccm.org_limits (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  max_conversation_recipients int NOT NULL DEFAULT 50 CHECK (max_conversation_recipients BETWEEN 1 AND 50),
  max_individual_recipients int NOT NULL DEFAULT 500 CHECK (max_individual_recipients BETWEEN 1 AND 50000),
  owner_review_threshold int NOT NULL DEFAULT 200,     -- personalisierter Versand darüber nur durch owner/admin
  contract_daily_cap int CHECK (contract_daily_cap > 0),
  per_user_hourly_sends int NOT NULL DEFAULT 20 CHECK (per_user_hourly_sends > 0),   -- Sendeaktionen, nicht Mails
  max_attachment_bytes int NOT NULL DEFAULT 10485760 CHECK (max_attachment_bytes BETWEEN 0 AND 20971520),
  warmup_stage int NOT NULL DEFAULT 1 REFERENCES ccm.warmup_stages(stage),
  warmup_held boolean NOT NULL DEFAULT false,
  warmup_reason text,
  warmup_reviewed_at timestamptz,
  paused_reason text,                       -- automatische Notbremse (Bounce/Spam) oder Betreiber
  paused_at timestamptz);

-- Freigegebene Testadressen für sending_mode = internal_only
CREATE TABLE IF NOT EXISTS ccm.test_recipients (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email_norm text NOT NULL CHECK (email_norm = lower(btrim(email_norm))),
  added_by text NOT NULL, added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, email_norm));

-- ---------- Absender ----------
CREATE TABLE IF NOT EXISTS ccm.sender_identities (
  sender_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  from_name text NOT NULL CHECK (length(btrim(from_name)) BETWEEN 1 AND 80 AND from_name !~ '[\r\n<>"]'),
  from_email text NOT NULL CHECK (from_email = lower(from_email) AND from_email ~ '^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$'),
  reply_to text CHECK (reply_to = lower(reply_to) AND reply_to ~ '^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$'),
  domain text NOT NULL,
  provider text NOT NULL DEFAULT 'resend' CHECK (provider IN ('resend')),
  provider_team text NOT NULL,              -- z. B. 'ryhcc-mail-external'
  provider_domain_id text,
  domain_status text NOT NULL DEFAULT 'pending' CHECK (domain_status IN ('verified','pending','failed')),
  api_key_enc bytea,                        -- AES-256-GCM, Schlüssel CCM_SECRET_KEY, AAD = sender_id; nur Senderechte, domaingebunden
  is_default boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (split_part(from_email, '@', 2) = domain));
CREATE UNIQUE INDEX IF NOT EXISTS sender_one_default ON ccm.sender_identities(org_id) WHERE is_default;

-- ---------- Benutzer und Mitgliedschaften (Ryh Identity) ----------
CREATE TABLE IF NOT EXISTS ccm.users (
  user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  identity_issuer text NOT NULL,
  identity_subject text NOT NULL,
  email_norm text CHECK (email_norm = lower(btrim(email_norm))),
  display_name text NOT NULL DEFAULT '' CHECK (length(display_name) <= 120),
  locale text CHECK (locale IN ('en','vi')),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
  created_at timestamptz NOT NULL DEFAULT now(), last_login timestamptz,
  UNIQUE (identity_issuer, identity_subject));

CREATE TABLE IF NOT EXISTS ccm.role_permissions (
  role text NOT NULL CHECK (role IN ('owner','admin','sender','viewer')),
  permission text NOT NULL,
  PRIMARY KEY (role, permission));
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES
  ('owner', ARRAY['messages.read','messages.write','messages.send','messages.send_individual','contacts.read','contacts.write','contacts.delete','contacts.import','inbox.read','inbox.write','org.settings','org.members','org.audit','usage.read']),
  ('admin', ARRAY['messages.read','messages.write','messages.send','messages.send_individual','contacts.read','contacts.write','contacts.delete','contacts.import','inbox.read','inbox.write','org.settings','org.members','org.audit','usage.read']),
  ('sender', ARRAY['messages.read','messages.write','messages.send','messages.send_individual','contacts.read','contacts.write','contacts.import','inbox.read','inbox.write','usage.read']),
  ('viewer', ARRAY['messages.read','contacts.read','inbox.read','usage.read'])) v(r, ps), unnest(ps) p
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS ccm.memberships (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  role text NOT NULL CHECK (role IN ('owner','admin','sender','viewer')),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
  granted_by text NOT NULL, granted_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id));

-- Anmeldevorgänge (OIDC state/nonce/PKCE), einmal nutzbar, 10 Minuten
CREATE TABLE IF NOT EXISTS ccm.login_flows (
  state_hash bytea PRIMARY KEY,
  nonce text NOT NULL, code_verifier text NOT NULL, return_to text NOT NULL DEFAULT '/',
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '10 minutes');

CREATE TABLE IF NOT EXISTS ccm.sessions (
  token_hash bytea PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  ip_prefix inet);
CREATE INDEX IF NOT EXISTS sessions_user ON ccm.sessions(user_id);

-- ---------- Kontakte ----------
CREATE TABLE IF NOT EXISTS ccm.contacts (
  contact_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email text NOT NULL CHECK (length(email) <= 254),
  email_norm text NOT NULL CHECK (email_norm = lower(btrim(email_norm)) AND email_norm ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
  first_name text CHECK (length(first_name) <= 80),
  last_name text CHECK (length(last_name) <= 80),
  salutation text CHECK (length(salutation) <= 80),
  organisation text CHECK (length(organisation) <= 120),
  locale text CHECK (length(locale) <= 5),
  tags text[] NOT NULL DEFAULT '{}' CHECK (cardinality(tags) <= 20),
  relationship text CHECK (relationship IN ('member','volunteer','partner','participant','supporter','other')),
  source text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','import','inbound')),
  source_note text CHECK (length(source_note) <= 200),
  import_id uuid,
  created_by uuid, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, email_norm));
CREATE INDEX IF NOT EXISTS contacts_org_tags ON ccm.contacts USING gin (tags);
CREATE INDEX IF NOT EXISTS contacts_org_name ON ccm.contacts(org_id, lower(coalesce(last_name,'')), lower(coalesce(first_name,'')));

-- Einwilligungen (Modul marketing; Struktur schon jetzt, damit Importe die Herkunft festhalten können)
CREATE TABLE IF NOT EXISTS ccm.consents (
  consent_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  purpose text NOT NULL CHECK (purpose IN ('marketing')),
  status text NOT NULL CHECK (status IN ('pending','granted','withdrawn')),
  at timestamptz NOT NULL DEFAULT now(),
  method text NOT NULL CHECK (method IN ('double_opt_in','form','imported_evidence','unsubscribe','manual_withdrawal')),
  text_version text, ip_prefix inet, evidence jsonb NOT NULL DEFAULT '{}'::jsonb);
CREATE INDEX IF NOT EXISTS consents_contact ON ccm.consents(contact_id, purpose, at DESC);

-- Sperrliste: Hash der normalisierten Adresse, überlebt das Löschen des Kontakts. Gilt für jeden Versand.
CREATE TABLE IF NOT EXISTS ccm.suppressions (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email_hash bytea NOT NULL,                -- sha256(org_id || ':' || email_norm)
  reason text NOT NULL CHECK (reason IN ('hard_bounce','complaint','unsubscribed','manual')),
  scope text NOT NULL DEFAULT 'all' CHECK (scope IN ('all','marketing')),
  at timestamptz NOT NULL DEFAULT now(),
  source_event text,
  PRIMARY KEY (org_id, email_hash, scope));

CREATE TABLE IF NOT EXISTS ccm.imports (
  import_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  created_by uuid NOT NULL,
  filename text NOT NULL CHECK (length(filename) <= 200),
  status text NOT NULL DEFAULT 'uploaded' CHECK (status IN ('uploaded','committing','committed','failed','discarded')),
  row_count int NOT NULL, columns jsonb NOT NULL, sample jsonb NOT NULL, suggested_mapping jsonb NOT NULL,
  data bytea CHECK (octet_length(data) <= 2097152),   -- Rohdaten; nach Übernahme oder Verwerfen gelöscht
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(), committed_at timestamptz,
  expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours');

-- ---------- Anhänge ----------
CREATE TABLE IF NOT EXISTS ccm.attachments (
  attachment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  direction text NOT NULL CHECK (direction IN ('out','in')),
  created_by uuid,
  filename text NOT NULL CHECK (length(filename) BETWEEN 1 AND 200 AND filename !~ '[\r\n/\\]'),
  content_type text NOT NULL CHECK (length(content_type) <= 100),
  size int NOT NULL CHECK (size > 0 AND size <= 20971520),
  sha256 bytea NOT NULL,
  scan_status text NOT NULL DEFAULT 'pending' CHECK (scan_status IN ('pending','clean','infected','error')),
  scan_detail text, scanned_at timestamptz,
  data bytea NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS attachments_pending ON ccm.attachments(created_at) WHERE scan_status = 'pending';

-- ---------- Nachrichten ----------
CREATE TABLE IF NOT EXISTS ccm.messages (
  message_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  created_by uuid NOT NULL,
  mode text NOT NULL CHECK (mode IN ('conversation','individual')),
  classification text CHECK (classification IN ('regular','marketing')),
  declaration_regular boolean NOT NULL DEFAULT false,
  declared_by uuid, declared_at timestamptz,
  state text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','queued','sending','sent','partially_failed','failed','cancelled')),
  version int NOT NULL DEFAULT 1,
  subject text NOT NULL DEFAULT '' CHECK (length(subject) <= 250 AND subject !~ '[\r\n]'),
  body_html text NOT NULL DEFAULT '' CHECK (length(body_html) <= 200000),   -- bereinigt
  to_addrs jsonb NOT NULL DEFAULT '[]', cc_addrs jsonb NOT NULL DEFAULT '[]', bcc_addrs jsonb NOT NULL DEFAULT '[]',
  recipient_contact_ids uuid[] NOT NULL DEFAULT '{}',
  recipient_tags text[] NOT NULL DEFAULT '{}',
  sender_id uuid REFERENCES ccm.sender_identities(sender_id),
  conversation_id uuid,
  in_reply_to text, references_hdr text,
  idempotency_key uuid,
  idempotency_fingerprint bytea,            -- sha256 über message_id + version + Bestätigung
  queued_by uuid, queued_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (classification IS NOT NULL OR state = 'draft'),
  CHECK (classification IS DISTINCT FROM 'marketing' OR state = 'draft' OR state = 'cancelled'),   -- zweite Sperre neben marketing_enabled
  CHECK (mode <> 'individual' OR classification IS DISTINCT FROM 'regular' OR state = 'draft' OR declaration_regular));
CREATE UNIQUE INDEX IF NOT EXISTS messages_idem ON ccm.messages(org_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS messages_org_state ON ccm.messages(org_id, state, updated_at DESC);

CREATE TABLE IF NOT EXISTS ccm.message_attachments (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  message_id uuid NOT NULL REFERENCES ccm.messages(message_id) ON DELETE CASCADE,
  attachment_id uuid NOT NULL REFERENCES ccm.attachments(attachment_id) ON DELETE CASCADE,
  position int NOT NULL DEFAULT 0,
  PRIMARY KEY (message_id, attachment_id));

-- ---------- Versandjobs: ein Job = genau eine Mail beim Provider ----------
-- conversation: ein Job je Nachricht; individual: ein Job je Empfänger.
-- provider_key ist fest je Job ('ccm-' || job_id) und geht als Idempotency-Key an Resend: Wiederholungen eines Jobs
-- liefern die erste Antwort zurück, verschiedene Jobs können sich nie einen Schlüssel teilen.
CREATE TABLE IF NOT EXISTS ccm.send_jobs (
  job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  message_id uuid NOT NULL REFERENCES ccm.messages(message_id),
  kind text NOT NULL CHECK (kind IN ('conversation','individual')),
  contact_id uuid,
  recipient_norm text,                      -- nur individual
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sending','sent','failed','cancelled','suppressed','unknown')),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  locked_until timestamptz,
  first_attempt_at timestamptz,             -- Resend hält Idempotency-Keys 24 h: danach keine automatische Wiederholung
  provider_key text GENERATED ALWAYS AS ('ccm-' || job_id::text) STORED UNIQUE,
  provider_email_id text UNIQUE,
  last_error text CHECK (length(last_error) <= 300),
  created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz,
  CHECK ((kind = 'individual') = (recipient_norm IS NOT NULL)));
CREATE UNIQUE INDEX IF NOT EXISTS send_jobs_one_conversation ON ccm.send_jobs(message_id) WHERE kind = 'conversation';
CREATE UNIQUE INDEX IF NOT EXISTS send_jobs_one_per_recipient ON ccm.send_jobs(message_id, recipient_norm) WHERE kind = 'individual';
CREATE INDEX IF NOT EXISTS send_jobs_due ON ccm.send_jobs(next_attempt_at) WHERE status IN ('queued','sending');

-- Empfänger und ihr Zustellstatus (conversation: alle To/Cc/Bcc an einem Job)
CREATE TABLE IF NOT EXISTS ccm.message_recipients (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  message_id uuid NOT NULL REFERENCES ccm.messages(message_id),
  job_id uuid NOT NULL REFERENCES ccm.send_jobs(job_id),
  email text NOT NULL, email_norm text NOT NULL, name text,
  role text NOT NULL CHECK (role IN ('to','cc','bcc','individual')),
  contact_id uuid,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sending','sent','delivered','delayed','bounced','complained','failed','suppressed','cancelled','unknown')),
  detail text CHECK (length(detail) <= 300),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (message_id, email_norm));
CREATE INDEX IF NOT EXISTS message_recipients_job ON ccm.message_recipients(job_id);

-- Webhook-Ereignisse: Doppelte über svix-id ausgeschlossen
CREATE TABLE IF NOT EXISTS ccm.delivery_events (
  event_id text PRIMARY KEY,                -- svix-id
  org_id text REFERENCES ccm.orgs(org_id),  -- NULL, wenn keinem Job zuzuordnen
  provider_email_id text,
  type text NOT NULL,
  occurred_at timestamptz,
  recipients text[] NOT NULL DEFAULT '{}',
  detail text CHECK (length(detail) <= 300),
  received_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS delivery_events_email ON ccm.delivery_events(provider_email_id);

-- ---------- Verbrauch (Limits jetzt, Abrechnung über RyhPay später) ----------
CREATE TABLE IF NOT EXISTS ccm.usage_ledger (
  id bigserial PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind IN ('email_reserved','email_released','email_sent','email_received')),
  quantity int NOT NULL,
  job_id uuid, message_id uuid,
  UNIQUE (job_id, kind));
CREATE INDEX IF NOT EXISTS usage_org_at ON ccm.usage_ledger(org_id, at);

-- ---------- Protokoll (nur ergänzen, Hash-Kette; nie Inhalte, Adressen oder Schlüssel) ----------
CREATE TABLE IF NOT EXISTS ccm.audit (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  org_id text, user_id uuid, actor_label text,
  action text NOT NULL, target_type text, target_id text,
  details jsonb NOT NULL DEFAULT '{}'::jsonb,
  ip_prefix inet,
  prev_hash bytea, hash bytea NOT NULL);

-- Zweite Sperre in SECURITY DEFINER-Funktionen: Ruft die API-Rolle auf, muss _org der Mandant der Transaktion sein.
CREATE OR REPLACE FUNCTION ccm.org_guard(_org text) RETURNS boolean LANGUAGE sql STABLE SET search_path = '' AS $f$
  SELECT session_user <> 'ccm_app' OR _org IS NOT DISTINCT FROM nullif(current_setting('ccm.org_id', true), '') $f$;

CREATE OR REPLACE FUNCTION ccm.log(_org text, _user uuid, _actor text, _action text, _ttype text, _tid text, _details jsonb, _ip inet)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE prev bytea; d jsonb := coalesce(_details, '{}'::jsonb); t timestamptz := clock_timestamp();
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('ccm.audit'));
  SELECT hash INTO prev FROM ccm.audit ORDER BY id DESC LIMIT 1;
  INSERT INTO ccm.audit(at, org_id, user_id, actor_label, action, target_type, target_id, details, ip_prefix, prev_hash, hash)
  VALUES (t, _org, _user, _actor, _action, _ttype, _tid, d, _ip, prev,
          public.digest(coalesce(prev, '\x'::bytea) || convert_to(jsonb_build_object('at', t, 'org', _org, 'user', _user,
            'actor', _actor, 'action', _action, 'tt', _ttype, 'tid', _tid, 'd', d, 'ip', _ip)::text, 'UTF8'), 'sha256'));
END $f$;
REVOKE ALL ON ccm.audit FROM PUBLIC;

-- ---------- Row-Level-Security ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['org_limits','test_recipients','sender_identities','contacts','consents','suppressions','imports',
                           'attachments','messages','message_attachments','send_jobs','message_recipients','usage_ledger']
  LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
  END LOOP;
END $$;
-- orgs: lesen nur die eigene; ändern nur über Funktionen bzw. Spaltenrechte unten
ALTER TABLE ccm.orgs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.orgs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant ON ccm.orgs;
CREATE POLICY tenant ON ccm.orgs USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org());
-- Der Eigentümer (Funktionen mit SECURITY DEFINER) braucht für Systemvorgänge Zugriff über alle Mandanten:
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['orgs','org_limits','test_recipients','sender_identities','contacts','consents','suppressions','imports',
                           'attachments','messages','message_attachments','send_jobs','message_recipients','usage_ledger']
  LOOP
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- ---------- Rechte ----------
REVOKE ALL ON ALL TABLES IN SCHEMA ccm FROM PUBLIC;
GRANT USAGE ON SCHEMA ccm TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.current_org() TO ccm_app, ccm_worker;
GRANT SELECT ON ccm.plans, ccm.warmup_stages, ccm.role_permissions TO ccm_app, ccm_worker;
GRANT SELECT ON ccm.orgs TO ccm_app, ccm_worker;
GRANT UPDATE (display_name, primary_color, logo_png, footer_text, default_locale) ON ccm.orgs TO ccm_app;
GRANT SELECT ON ccm.org_limits, ccm.test_recipients TO ccm_app, ccm_worker;
GRANT SELECT (sender_id, org_id, from_name, from_email, reply_to, domain, provider, domain_status, is_default)
  ON ccm.sender_identities TO ccm_app;
GRANT SELECT ON ccm.sender_identities TO ccm_worker;          -- inkl. api_key_enc, nur der Worker entschlüsselt
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.contacts, ccm.imports TO ccm_app;
GRANT SELECT ON ccm.contacts TO ccm_worker;
GRANT SELECT ON ccm.consents, ccm.suppressions TO ccm_app, ccm_worker;
GRANT SELECT, INSERT, DELETE ON ccm.attachments TO ccm_app;
GRANT SELECT ON ccm.attachments TO ccm_worker;
GRANT UPDATE (scan_status, scan_detail, scanned_at) ON ccm.attachments TO ccm_worker;   -- Virenprüfung nur im Worker
GRANT SELECT, INSERT, DELETE ON ccm.messages, ccm.message_attachments TO ccm_app;
GRANT UPDATE (classification, declaration_regular, declared_by, declared_at, version, subject, body_html, to_addrs, cc_addrs,
              bcc_addrs, recipient_contact_ids, recipient_tags, updated_at) ON ccm.messages TO ccm_app;   -- state nur über ccm.enqueue_message / ccm.cancel_message
GRANT SELECT ON ccm.messages, ccm.message_attachments TO ccm_worker;
GRANT SELECT ON ccm.send_jobs, ccm.message_recipients, ccm.usage_ledger TO ccm_app, ccm_worker;
-- send_jobs/message_recipients/usage_ledger schreiben nur Funktionen (Warteschlange, Worker, Webhook)
RESET ROLE;
