-- RyhCC Mail – Strang Domains/Postfächer (Business-Mail über einen eigenen Mailcow-Server, siehe docs/MAILSERVER.md)
--
-- RyhCC Mail ist die Steuerebene: Der Sollzustand (Domains, Postfächer, Aliasse, Verteiler, Weiterleitungen, App-Passwörter)
-- liegt hier; der Worker (core/ccm/w_domains.py) gleicht ihn über die Mailcow-REST-API ab. Solange kein Mailcow-Server
-- konfiguriert ist (MAILCOW_API_URL leer), bleibt alles im Zustand 'pending_infrastructure' – nichts ist live.
--
-- Regeln dieser Migration:
--   * Domains sind global eindeutig (eine Domain gehört höchstens einer Organisation), öffentliche Anbieter-Domains
--     (Blockliste) und Subdomains einer fremden, bestätigten Domain sind gesperrt. Anlegen nur über ccm.mail_domain_claim.
--   * Postfächer/Aliasse/Verteiler nur auf Domains mit bestätigtem Eigentum (TXT-Eintrag), Zweck 'business'.
--   * Eine Adresse ist über Postfächer, Aliasse und Verteiler hinweg eindeutig (Trigger ccm.mail_address_guard).
--   * Externe Weiterleitung nur, wenn die Organisation sie ausdrücklich erlaubt (ccm.mail_settings.external_forwarding).
--   * Speicher: Summe der Postfach-Kontingente + Anhänge ≤ Tarif (ccm.plans.storage_bytes, über ccm.quota_check).
--   * Passwörter werden nie gespeichert (Postfach-Passwort zufällig und verworfen; App-Passwörter nur einmal angezeigt).
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Rechte
-- =====================================================================================================
INSERT INTO ccm.role_permissions(role, permission) VALUES
  ('owner', 'domains.manage'), ('admin', 'domains.manage'),
  ('owner', 'mailboxes.manage'), ('admin', 'mailboxes.manage'),
  ('owner', 'mailboxes.read'), ('admin', 'mailboxes.read'), ('sender', 'mailboxes.read'), ('viewer', 'mailboxes.read')
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Tabellen
-- =====================================================================================================
-- Gesperrte Domains (öffentliche Anbieter, reservierte Namen, Plattform-Domains des Betreibers). Gilt inkl. aller Subdomains.
CREATE TABLE IF NOT EXISTS ccm.mail_domain_blocklist (
  domain text PRIMARY KEY CHECK (domain = lower(domain) AND length(domain) BETWEEN 2 AND 253),
  reason text NOT NULL DEFAULT 'public_provider' CHECK (reason IN ('public_provider','reserved','platform','abuse')),
  added_at timestamptz NOT NULL DEFAULT now());
INSERT INTO ccm.mail_domain_blocklist(domain, reason)
SELECT d, 'public_provider' FROM unnest(ARRAY[
  'gmail.com','googlemail.com','google.com','outlook.com','hotmail.com','hotmail.de','live.com','live.de','msn.com',
  'microsoft.com','office365.com','onmicrosoft.com','yahoo.com','yahoo.de','yahoo.com.vn','ymail.com','rocketmail.com',
  'icloud.com','me.com','mac.com','apple.com','aol.com','aim.com','gmx.de','gmx.net','gmx.com','gmx.at','gmx.ch','web.de',
  't-online.de','freenet.de','arcor.de','1und1.de','ionos.de','mail.de','posteo.de','mailbox.org','proton.me',
  'protonmail.com','protonmail.ch','pm.me','tutanota.com','tutanota.de','tuta.io','tuta.com','zoho.com','zohomail.com',
  'yandex.ru','yandex.com','mail.ru','qq.com','163.com','126.com','sina.com','mail.com','email.com','fastmail.com',
  'hey.com','gmx.us','inbox.com','hushmail.com','naver.com','daum.net','vnn.vn','fpt.vn','viettel.vn'
]) d
ON CONFLICT DO NOTHING;
INSERT INTO ccm.mail_domain_blocklist(domain, reason)
SELECT d, 'reserved' FROM unnest(ARRAY['example.com','example.org','example.net','localhost','invalid','local','arpa'])  d
ON CONFLICT DO NOTHING;

-- Einstellungen je Organisation
CREATE TABLE IF NOT EXISTS ccm.mail_settings (
  org_id text PRIMARY KEY REFERENCES ccm.orgs(org_id),
  external_forwarding boolean NOT NULL DEFAULT false,   -- Weiterleitung/Verteiler an fremde Domains (Missbrauchs-/Datenabflussrisiko)
  updated_by uuid, updated_at timestamptz NOT NULL DEFAULT now());

-- Abgleichzustand (für alle Objekte gleich):
--   not_required          nichts abzugleichen (Domain noch nicht bestätigt, Marketing-Domain)
--   pending_infrastructure Mailcow ist (noch) nicht konfiguriert – wird übernommen, sobald es ihn gibt
--   pending               wartet auf den Worker      synced  abgeglichen      error  Fehler, erneuter Versuch mit Backoff
--   unsupported           mit Mailcow allein nicht abbildbar (moderierte Verteiler) – siehe docs/MAILSERVER.md
CREATE TABLE IF NOT EXISTS ccm.mail_domains (
  domain_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  domain text NOT NULL CHECK (domain = lower(domain) AND length(domain) BETWEEN 4 AND 253
                              AND domain ~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$'),
  purpose text NOT NULL CHECK (purpose IN ('business','marketing')),
  status text NOT NULL DEFAULT 'pending_dns' CHECK (status IN ('pending_dns','verified','active','suspended')),
  verify_token text NOT NULL CHECK (verify_token ~ '^[a-z0-9]{32}$'),
  verified_at timestamptz,
  suspended_reason text CHECK (length(suspended_reason) <= 200),
  dkim_selector text NOT NULL DEFAULT 'dkim' CHECK (dkim_selector ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
  dkim_txt text CHECK (length(dkim_txt) <= 4096),            -- öffentlicher DKIM-Eintrag aus Mailcow (v=DKIM1;k=rsa;p=…)
  dmarc_policy text NOT NULL DEFAULT 'none' CHECK (dmarc_policy IN ('none','quarantine','reject')),
  dmarc_rua text CHECK (length(dmarc_rua) <= 254 AND dmarc_rua = lower(dmarc_rua)
                        AND dmarc_rua ~ '^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$'),
  mta_sts boolean NOT NULL DEFAULT false,
  tls_rpt boolean NOT NULL DEFAULT false,
  marketing_records jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(marketing_records) = 'array'),  -- vom Betreiber (Resend)
  last_check_at timestamptz,
  last_check_overall text CHECK (last_check_overall IN ('ok','warning','error')),
  sync_state text NOT NULL DEFAULT 'not_required'
    CHECK (sync_state IN ('not_required','pending_infrastructure','pending','synced','error','unsupported')),
  sync_attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  mailcow_synced_at timestamptz,
  delete_after timestamptz,                                    -- Löschung angefordert (Domain muss leer sein)
  deleted_at timestamptz,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS mail_domains_unique ON ccm.mail_domains(domain) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS mail_domains_org ON ccm.mail_domains(org_id, created_at);
CREATE INDEX IF NOT EXISTS mail_domains_sync ON ccm.mail_domains(next_attempt_at) WHERE sync_state IN ('pending','pending_infrastructure','error');

-- Ergebnisse der DNS-Prüfung (eine Zeile je Prüfung, Einträge je Record in results)
CREATE TABLE IF NOT EXISTS ccm.mail_domain_checks (
  check_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  domain_id uuid NOT NULL REFERENCES ccm.mail_domains(domain_id) ON DELETE CASCADE,
  checked_at timestamptz NOT NULL DEFAULT now(),
  checked_by uuid,
  kind text NOT NULL DEFAULT 'full' CHECK (kind IN ('full','ownership')),
  overall text NOT NULL CHECK (overall IN ('ok','warning','error')),
  results jsonb NOT NULL CHECK (jsonb_typeof(results) = 'array'));
CREATE INDEX IF NOT EXISTS domain_checks_domain ON ccm.mail_domain_checks(domain_id, checked_at DESC);

CREATE TABLE IF NOT EXISTS ccm.mailboxes (
  mailbox_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  domain_id uuid NOT NULL REFERENCES ccm.mail_domains(domain_id),
  local_part text NOT NULL CHECK (local_part ~ '^[a-z0-9]([a-z0-9._+-]{0,62}[a-z0-9])?$' AND local_part !~ '\.\.'),
  address text NOT NULL CHECK (address = lower(address)),        -- gesetzt vom Trigger aus local_part und Domain
  kind text NOT NULL CHECK (kind IN ('personal','shared')),
  display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 120 AND display_name !~ '[\r\n<>"]'),
  owner_user_id uuid REFERENCES ccm.users(user_id),
  quota_bytes bigint NOT NULL CHECK (quota_bytes BETWEEN 52428800 AND 1099511627776 AND quota_bytes % 1048576 = 0),
  used_bytes bigint CHECK (used_bytes >= 0),                     -- aus Mailcow (Worker)
  usage_at timestamptz,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','deleting','deleted')),
  forward_to text[] NOT NULL DEFAULT '{}' CHECK (cardinality(forward_to) <= 10),
  forward_keep_copy boolean NOT NULL DEFAULT true,
  sync_state text NOT NULL DEFAULT 'pending'
    CHECK (sync_state IN ('not_required','pending_infrastructure','pending','synced','error','unsupported')),
  sync_attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  mailcow_synced_at timestamptz,
  mailcow_forward_alias_id bigint,                               -- Mailcow-Alias mit Adresse = Postfach (Weiterleitung)
  delete_after timestamptz,                                      -- Ende der Schonfrist (30 Tage), danach endgültig löschen
  deleted_at timestamptz,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((kind = 'personal') = (owner_user_id IS NOT NULL)),
  CHECK (status <> 'deleting' OR delete_after IS NOT NULL));
CREATE UNIQUE INDEX IF NOT EXISTS mailboxes_address ON ccm.mailboxes(address) WHERE status <> 'deleted';
CREATE INDEX IF NOT EXISTS mailboxes_org ON ccm.mailboxes(org_id, address);
CREATE INDEX IF NOT EXISTS mailboxes_owner ON ccm.mailboxes(owner_user_id) WHERE owner_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS mailboxes_sync ON ccm.mailboxes(next_attempt_at) WHERE status <> 'deleted';

-- Mitglieder gemeinsamer Postfächer und ihre Rechte
CREATE TABLE IF NOT EXISTS ccm.mailbox_members (
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  can_read boolean NOT NULL DEFAULT true,
  can_send_as boolean NOT NULL DEFAULT false,
  can_manage boolean NOT NULL DEFAULT false,
  added_by uuid, added_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (mailbox_id, user_id));
CREATE INDEX IF NOT EXISTS mailbox_members_user ON ccm.mailbox_members(user_id);

-- Aliasse: Adresse → Postfächer (IDs) und/oder Adressen (intern = Domain der Organisation, sonst extern)
CREATE TABLE IF NOT EXISTS ccm.mail_aliases (
  alias_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  domain_id uuid NOT NULL REFERENCES ccm.mail_domains(domain_id),
  local_part text NOT NULL CHECK (local_part ~ '^[a-z0-9]([a-z0-9._+-]{0,62}[a-z0-9])?$' AND local_part !~ '\.\.'),
  address text NOT NULL CHECK (address = lower(address)),
  target_mailbox_ids uuid[] NOT NULL DEFAULT '{}' CHECK (cardinality(target_mailbox_ids) <= 50),
  target_addresses text[] NOT NULL DEFAULT '{}' CHECK (cardinality(target_addresses) <= 20),
  description text CHECK (length(description) <= 200),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','deleting','deleted')),
  sync_state text NOT NULL DEFAULT 'pending'
    CHECK (sync_state IN ('not_required','pending_infrastructure','pending','synced','error','unsupported')),
  sync_attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  mailcow_synced_at timestamptz,
  mailcow_alias_id bigint,
  deleted_at timestamptz,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS mail_aliases_address ON ccm.mail_aliases(address) WHERE status <> 'deleted';
CREATE INDEX IF NOT EXISTS mail_aliases_org ON ccm.mail_aliases(org_id, address);

-- Verteiler (Mailinglisten). In Mailcow als Alias abgebildet; Moderation/Absenderbeschränkung braucht einen Listen-
-- Prozessor (noch nicht vorhanden) → sync_state 'unsupported', bis es ihn gibt (docs/MAILSERVER.md).
CREATE TABLE IF NOT EXISTS ccm.mail_lists (
  list_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  domain_id uuid NOT NULL REFERENCES ccm.mail_domains(domain_id),
  local_part text NOT NULL CHECK (local_part ~ '^[a-z0-9]([a-z0-9._+-]{0,62}[a-z0-9])?$' AND local_part !~ '\.\.'),
  address text NOT NULL CHECK (address = lower(address)),
  display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 120 AND display_name !~ '[\r\n<>"]'),
  moderation text NOT NULL DEFAULT 'none' CHECK (moderation IN ('none','members_only','moderated')),
  allowed_senders text[] NOT NULL DEFAULT '{}' CHECK (cardinality(allowed_senders) <= 50),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled','deleting','deleted')),
  sync_state text NOT NULL DEFAULT 'pending'
    CHECK (sync_state IN ('not_required','pending_infrastructure','pending','synced','error','unsupported')),
  sync_attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200),
  mailcow_synced_at timestamptz,
  mailcow_alias_id bigint,
  deleted_at timestamptz,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS mail_lists_address ON ccm.mail_lists(address) WHERE status <> 'deleted';
CREATE INDEX IF NOT EXISTS mail_lists_org ON ccm.mail_lists(org_id, address);

CREATE TABLE IF NOT EXISTS ccm.mail_list_members (
  member_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  list_id uuid NOT NULL REFERENCES ccm.mail_lists(list_id) ON DELETE CASCADE,
  mailbox_id uuid REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  email text CHECK (email = lower(email) AND length(email) <= 254 AND email ~ '^[a-z0-9._%+''-]+@[a-z0-9.-]+\.[a-z]{2,}$'),
  added_at timestamptz NOT NULL DEFAULT now(),
  CHECK (num_nonnulls(mailbox_id, email) = 1),
  UNIQUE (list_id, mailbox_id), UNIQUE (list_id, email));

-- App-Passwörter für IMAP/SMTP-Clients. Das Passwort selbst wird nie gespeichert (nur die ID in Mailcow).
CREATE TABLE IF NOT EXISTS ccm.mail_app_passwords (
  app_password_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  mailbox_id uuid NOT NULL REFERENCES ccm.mailboxes(mailbox_id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES ccm.users(user_id),
  name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60 AND name !~ '[\r\n<>"]'),
  protocols text[] NOT NULL CHECK (protocols <@ ARRAY['imap','smtp','dav']::text[] AND cardinality(protocols) >= 1),
  mailcow_id bigint,
  created_at timestamptz NOT NULL DEFAULT now(),
  revoked_at timestamptz,
  remote_deleted_at timestamptz,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error text CHECK (length(last_error) <= 200));
CREATE INDEX IF NOT EXISTS mail_app_passwords_mb ON ccm.mail_app_passwords(mailbox_id, user_id);

-- =====================================================================================================
-- Row-Level-Security
-- =====================================================================================================
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['mail_settings','mail_domains','mail_domain_checks','mailboxes','mailbox_members','mail_aliases',
                           'mail_lists','mail_list_members','mail_app_passwords'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- =====================================================================================================
-- Adressen: aus Domain ableiten, über alle drei Arten eindeutig, Domain muss zur Organisation gehören
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mail_address_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.mail_domains; addr text; self uuid;
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.local_part = OLD.local_part AND NEW.domain_id = OLD.domain_id
     AND NOT (OLD.status = 'deleted' AND NEW.status <> 'deleted') THEN
    NEW.address := OLD.address;
    RETURN NEW;
  END IF;
  SELECT * INTO d FROM ccm.mail_domains WHERE domain_id = NEW.domain_id AND deleted_at IS NULL;
  IF NOT FOUND OR d.org_id <> NEW.org_id THEN PERFORM ccm.fail('not_found'); END IF;
  addr := NEW.local_part || '@' || d.domain;
  NEW.address := addr;
  IF NEW.status = 'deleted' THEN RETURN NEW; END IF;
  PERFORM pg_advisory_xact_lock(hashtext('ccm.mail_address:' || addr));
  self := coalesce(to_jsonb(NEW)->>'mailbox_id', to_jsonb(NEW)->>'alias_id', to_jsonb(NEW)->>'list_id')::uuid;
  IF EXISTS (SELECT 1 FROM ccm.mailboxes m WHERE m.address = addr AND m.status <> 'deleted' AND m.mailbox_id <> self)
     OR EXISTS (SELECT 1 FROM ccm.mail_aliases a WHERE a.address = addr AND a.status <> 'deleted' AND a.alias_id <> self)
     OR EXISTS (SELECT 1 FROM ccm.mail_lists l WHERE l.address = addr AND l.status <> 'deleted' AND l.list_id <> self) THEN
    PERFORM ccm.fail('address_taken');
  END IF;
  RETURN NEW;
END $f$;
DROP TRIGGER IF EXISTS mail_address_guard ON ccm.mailboxes;
CREATE TRIGGER mail_address_guard BEFORE INSERT OR UPDATE ON ccm.mailboxes FOR EACH ROW EXECUTE FUNCTION ccm.mail_address_guard();
DROP TRIGGER IF EXISTS mail_address_guard ON ccm.mail_aliases;
CREATE TRIGGER mail_address_guard BEFORE INSERT OR UPDATE ON ccm.mail_aliases FOR EACH ROW EXECUTE FUNCTION ccm.mail_address_guard();
DROP TRIGGER IF EXISTS mail_address_guard ON ccm.mail_lists;
CREATE TRIGGER mail_address_guard BEFORE INSERT OR UPDATE ON ccm.mail_lists FOR EACH ROW EXECUTE FUNCTION ccm.mail_address_guard();

-- =====================================================================================================
-- Domains: Anspruch, Bestätigung, Prüfergebnis
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mail_domain_blocked(_domain text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.mail_domain_blocklist b WHERE _domain = b.domain OR right(_domain, length(b.domain) + 1) = '.' || b.domain) $f$;

-- Gehört _domain (oder eine übergeordnete Domain) bereits einer anderen Organisation mit bestätigtem Eigentum?
CREATE OR REPLACE FUNCTION ccm.mail_domain_conflict(_org text, _domain text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.mail_domains d
                  WHERE d.org_id <> _org AND d.deleted_at IS NULL AND d.status <> 'pending_dns'
                    AND (d.domain = _domain OR right(_domain, length(d.domain) + 1) = '.' || d.domain)) $f$;

-- Domain beanspruchen. Unbestätigte Ansprüche einer anderen Organisation verfallen nach 14 Tagen (gegen Blockieren).
CREATE OR REPLACE FUNCTION ccm.mail_domain_claim(_org text, _actor uuid, _domain text, _purpose text, _token text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE dom text := lower(btrim(coalesce(_domain, ''))); ex ccm.mail_domains; id uuid;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF length(dom) NOT BETWEEN 4 AND 253 OR dom !~ '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$'
     OR _purpose NOT IN ('business','marketing') THEN
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('domain', 'invalid')));
  END IF;
  IF ccm.mail_domain_blocked(dom) THEN PERFORM ccm.fail('domain_blocked'); END IF;
  PERFORM pg_advisory_xact_lock(hashtext('ccm.mail_domain:' || dom));
  SELECT * INTO ex FROM ccm.mail_domains WHERE domain = dom AND deleted_at IS NULL;
  IF FOUND THEN
    IF ex.org_id = _org THEN PERFORM ccm.fail('domain_exists'); END IF;
    IF ex.status = 'pending_dns' AND ex.created_at < now() - interval '14 days'
       AND NOT EXISTS (SELECT 1 FROM ccm.mailboxes m WHERE m.domain_id = ex.domain_id)
       AND NOT EXISTS (SELECT 1 FROM ccm.mail_aliases a WHERE a.domain_id = ex.domain_id)
       AND NOT EXISTS (SELECT 1 FROM ccm.mail_lists l WHERE l.domain_id = ex.domain_id) THEN
      DELETE FROM ccm.mail_domains WHERE domain_id = ex.domain_id;
      PERFORM ccm.log(ex.org_id, NULL, 'system', 'domain.claim_expired', 'domain', ex.domain_id::text, '{}'::jsonb, NULL);
    ELSE
      PERFORM ccm.fail('domain_taken');
    END IF;
  END IF;
  IF ccm.mail_domain_conflict(_org, dom) THEN PERFORM ccm.fail('domain_taken'); END IF;
  IF (SELECT count(*) FROM ccm.mail_domains d WHERE d.org_id = _org AND d.deleted_at IS NULL) >= 50 THEN
    PERFORM ccm.fail('limit_reached', jsonb_build_object('kind', 'domains', 'limit', 50));
  END IF;
  INSERT INTO ccm.mail_domains(org_id, domain, purpose, verify_token, created_by)
  VALUES (_org, dom, _purpose, _token, _actor) RETURNING domain_id INTO id;
  INSERT INTO ccm.mail_settings(org_id) VALUES (_org) ON CONFLICT DO NOTHING;
  RETURN id;
END $f$;

-- Eigentum bestätigt (die API hat den TXT-Eintrag geprüft). Prüft erneut auf Konflikte mit anderen Organisationen.
CREATE OR REPLACE FUNCTION ccm.mail_domain_mark_verified(_org text, _id uuid, _sync_state text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.mail_domains;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO d FROM ccm.mail_domains WHERE domain_id = _id AND org_id = _org AND deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF d.status <> 'pending_dns' THEN RETURN; END IF;
  IF ccm.mail_domain_conflict(_org, d.domain) THEN PERFORM ccm.fail('domain_taken'); END IF;
  UPDATE ccm.mail_domains
     SET status = 'verified', verified_at = now(), updated_at = now(),
         sync_state = CASE WHEN purpose = 'business' THEN _sync_state ELSE 'not_required' END, next_attempt_at = now()
   WHERE domain_id = _id;
END $f$;

-- Prüfergebnis speichern; Status active ↔ verified je nachdem, ob die Pflichteinträge stimmen
CREATE OR REPLACE FUNCTION ccm.mail_domain_record_check(_org text, _id uuid, _actor uuid, _kind text, _overall text,
                                                        _results jsonb, _ready boolean)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.mail_domains; cid uuid;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO d FROM ccm.mail_domains WHERE domain_id = _id AND org_id = _org AND deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  INSERT INTO ccm.mail_domain_checks(org_id, domain_id, checked_by, kind, overall, results)
  VALUES (_org, _id, _actor, _kind, _overall, _results) RETURNING check_id INTO cid;
  UPDATE ccm.mail_domains SET last_check_at = now(), last_check_overall = _overall, updated_at = now(),
         status = CASE WHEN _kind <> 'full' OR status IN ('pending_dns','suspended') THEN status
                       WHEN _ready AND (purpose = 'marketing' OR mailcow_synced_at IS NOT NULL) THEN 'active'
                       ELSE 'verified' END
   WHERE domain_id = _id;
  -- höchstens 50 Prüfungen je Domain aufbewahren
  DELETE FROM ccm.mail_domain_checks WHERE domain_id = _id AND check_id IN (
    SELECT check_id FROM ccm.mail_domain_checks WHERE domain_id = _id ORDER BY checked_at DESC OFFSET 50);
  RETURN cid;
END $f$;

-- Nur Betreiber (psql als Eigentümer): sperren/entsperren, Marketing-Einträge (Resend) hinterlegen
CREATE OR REPLACE FUNCTION ccm.mail_domain_suspend(_domain text, _operator text, _suspend boolean, _reason text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.mail_domains;
BEGIN
  SELECT * INTO d FROM ccm.mail_domains WHERE domain = lower(_domain) AND deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  UPDATE ccm.mail_domains
     SET status = CASE WHEN _suspend THEN 'suspended' WHEN verified_at IS NULL THEN 'pending_dns' ELSE 'verified' END,
         suspended_reason = CASE WHEN _suspend THEN left(_reason, 200) END, updated_at = now(),
         sync_state = CASE WHEN purpose = 'business' AND verified_at IS NOT NULL THEN 'pending' ELSE sync_state END,
         next_attempt_at = now()
   WHERE domain_id = d.domain_id;
  UPDATE ccm.mailboxes SET sync_state = 'pending', next_attempt_at = now() WHERE domain_id = d.domain_id AND status <> 'deleted';
  PERFORM ccm.log(d.org_id, NULL, 'operator:' || coalesce(_operator, '?'), CASE WHEN _suspend THEN 'domain.suspended' ELSE 'domain.unsuspended' END,
                  'domain', d.domain_id::text, '{}'::jsonb, NULL);
END $f$;

CREATE OR REPLACE FUNCTION ccm.mail_domain_set_marketing_records(_domain text, _operator text, _records jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE d ccm.mail_domains; r jsonb;
BEGIN
  SELECT * INTO d FROM ccm.mail_domains WHERE domain = lower(_domain) AND deleted_at IS NULL FOR UPDATE;
  IF NOT FOUND OR d.purpose <> 'marketing' THEN PERFORM ccm.fail('not_found'); END IF;
  IF jsonb_typeof(_records) <> 'array' OR jsonb_array_length(_records) > 20 THEN PERFORM ccm.fail('invalid'); END IF;
  FOR r IN SELECT * FROM jsonb_array_elements(_records) LOOP
    IF NOT (r ? 'type' AND r ? 'name' AND r ? 'value') OR r->>'type' NOT IN ('TXT','MX','CNAME')
       OR length(r->>'name') > 253 OR length(r->>'value') > 2048 THEN
      PERFORM ccm.fail('invalid');
    END IF;
  END LOOP;
  UPDATE ccm.mail_domains SET marketing_records = _records, updated_at = now() WHERE domain_id = d.domain_id;
  PERFORM ccm.log(d.org_id, NULL, 'operator:' || coalesce(_operator, '?'), 'domain.marketing_records', 'domain',
                  d.domain_id::text, jsonb_build_object('count', jsonb_array_length(_records)), NULL);
END $f$;

-- =====================================================================================================
-- Speicher: Postfach-Kontingente + Anhänge ≤ Tarif (ccm.quota_check 'storage_bytes' liefert Grenze und Anhänge)
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mail_storage(_org text, _adding bigint DEFAULT 0)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE q jsonb; lim bigint; att bigint; alloc bigint; used bigint;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  q := ccm.quota_check(_org, 'storage_bytes', 0);
  lim := (q->>'limit')::bigint;
  att := coalesce((q->>'used')::bigint, 0);
  SELECT coalesce(sum(m.quota_bytes), 0), coalesce(sum(m.used_bytes), 0) INTO alloc, used
    FROM ccm.mailboxes m WHERE m.org_id = _org AND m.status <> 'deleted';
  RETURN jsonb_build_object('kind', 'storage_bytes', 'limit', lim, 'attachments_bytes', att, 'mailbox_allocated_bytes', alloc,
                            'mailbox_used_bytes', used, 'adding', _adding,
                            'available_bytes', CASE WHEN lim IS NULL THEN NULL ELSE greatest(lim - att - alloc, 0) END,
                            'allowed', lim IS NULL OR att + alloc + greatest(_adding, 0) <= lim);
END $f$;

-- Wirksame Weiterleitungsziele: interne Adressen (Domains der Organisation) immer, externe nur mit Freigabe
CREATE OR REPLACE FUNCTION ccm.mail_effective_targets(_org text, _targets text[]) RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce(array_agg(t ORDER BY t), '{}') FROM unnest(_targets) t
   WHERE EXISTS (SELECT 1 FROM ccm.mail_domains d WHERE d.org_id = _org AND d.deleted_at IS NULL
                                                   AND d.domain = split_part(t, '@', 2))
      OR coalesce((SELECT s.external_forwarding FROM ccm.mail_settings s WHERE s.org_id = _org), false) $f$;

-- =====================================================================================================
-- Worker: Abgleich mit Mailcow (alle Mandanten). Vergabe mit Lease über next_attempt_at, SKIP LOCKED.
-- Jede Zeile: {"kind": domain|mailbox|alias|list|app_password, "id", "org_id", ...Sollzustand}
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.mail_sync_claim(_limit int, _lease interval DEFAULT interval '5 minutes')
RETURNS SETOF jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int := greatest(least(coalesce(_limit, 20), 200), 1); r record;
BEGIN
  -- 1. Domains (nur bestätigte Business-Domains)
  FOR r IN
    SELECT d.*, p.storage_bytes FROM ccm.mail_domains d JOIN ccm.orgs o USING (org_id) JOIN ccm.plans p ON p.plan_id = o.plan_id
     WHERE d.purpose = 'business' AND d.verified_at IS NOT NULL AND d.deleted_at IS NULL AND d.next_attempt_at <= now()
       AND (d.sync_state IN ('pending','pending_infrastructure','error') OR d.delete_after <= now())
     ORDER BY d.next_attempt_at LIMIT n FOR UPDATE OF d SKIP LOCKED
  LOOP
    UPDATE ccm.mail_domains SET next_attempt_at = now() + _lease WHERE domain_id = r.domain_id;
    n := n - 1;
    RETURN NEXT jsonb_build_object('kind', 'domain', 'id', r.domain_id, 'org_id', r.org_id, 'domain', r.domain,
      'active', r.status <> 'suspended', 'delete', r.delete_after IS NOT NULL AND r.delete_after <= now(),
      'dkim_selector', r.dkim_selector, 'storage_bytes', r.storage_bytes, 'has_dkim', r.dkim_txt IS NOT NULL);
  END LOOP;
  IF n <= 0 THEN RETURN; END IF;
  -- 2. Postfächer (Domain muss in Mailcow existieren)
  FOR r IN
    SELECT m.*, d.domain, d.status AS domain_status FROM ccm.mailboxes m JOIN ccm.mail_domains d USING (domain_id)
     WHERE m.status <> 'deleted' AND d.mailcow_synced_at IS NOT NULL AND d.deleted_at IS NULL AND m.next_attempt_at <= now()
       AND (m.sync_state IN ('pending','pending_infrastructure','error') OR (m.status = 'deleting' AND m.delete_after <= now()))
     ORDER BY m.next_attempt_at LIMIT n FOR UPDATE OF m SKIP LOCKED
  LOOP
    UPDATE ccm.mailboxes SET next_attempt_at = now() + _lease WHERE mailbox_id = r.mailbox_id;
    n := n - 1;
    RETURN NEXT jsonb_build_object('kind', 'mailbox', 'id', r.mailbox_id, 'org_id', r.org_id, 'address', r.address,
      'local_part', r.local_part, 'domain', r.domain, 'name', r.display_name, 'quota_bytes', r.quota_bytes,
      'active', r.status = 'active' AND r.domain_status <> 'suspended',
      'delete', r.status = 'deleting' AND r.delete_after <= now(),
      'sender_acl', CASE WHEN r.kind = 'personal' THEN coalesce((
          SELECT jsonb_agg(s.address ORDER BY s.address) FROM ccm.mailbox_members mm JOIN ccm.mailboxes s USING (mailbox_id)
           WHERE mm.user_id = r.owner_user_id AND mm.can_send_as AND s.org_id = r.org_id AND s.status = 'active'), '[]'::jsonb)
        ELSE '[]'::jsonb END,
      'forward_to', to_jsonb(ccm.mail_effective_targets(r.org_id, r.forward_to)), 'forward_keep_copy', r.forward_keep_copy,
      'forward_alias_id', r.mailcow_forward_alias_id);
  END LOOP;
  IF n <= 0 THEN RETURN; END IF;
  -- 3. Aliasse
  FOR r IN
    SELECT a.*, d.status AS domain_status FROM ccm.mail_aliases a JOIN ccm.mail_domains d USING (domain_id)
     WHERE a.status <> 'deleted' AND d.mailcow_synced_at IS NOT NULL AND d.deleted_at IS NULL AND a.next_attempt_at <= now()
       AND (a.sync_state IN ('pending','pending_infrastructure','error') OR a.status = 'deleting')
     ORDER BY a.next_attempt_at LIMIT n FOR UPDATE OF a SKIP LOCKED
  LOOP
    UPDATE ccm.mail_aliases SET next_attempt_at = now() + _lease WHERE alias_id = r.alias_id;
    n := n - 1;
    RETURN NEXT jsonb_build_object('kind', 'alias', 'id', r.alias_id, 'org_id', r.org_id, 'address', r.address,
      'active', r.status = 'active' AND r.domain_status <> 'suspended', 'delete', r.status = 'deleting',
      'mailcow_alias_id', r.mailcow_alias_id,
      'goto', (SELECT to_jsonb(coalesce(array_agg(DISTINCT x ORDER BY x), '{}')) FROM (
                 SELECT m.address AS x FROM ccm.mailboxes m
                  WHERE m.mailbox_id = ANY (r.target_mailbox_ids) AND m.org_id = r.org_id AND m.status = 'active'
                 UNION SELECT unnest(ccm.mail_effective_targets(r.org_id, r.target_addresses))) g));
  END LOOP;
  IF n <= 0 THEN RETURN; END IF;
  -- 4. Verteiler
  FOR r IN
    SELECT l.*, d.status AS domain_status FROM ccm.mail_lists l JOIN ccm.mail_domains d USING (domain_id)
     WHERE l.status <> 'deleted' AND d.mailcow_synced_at IS NOT NULL AND d.deleted_at IS NULL AND l.next_attempt_at <= now()
       AND (l.sync_state IN ('pending','pending_infrastructure','error') OR l.status = 'deleting')
     ORDER BY l.next_attempt_at LIMIT n FOR UPDATE OF l SKIP LOCKED
  LOOP
    UPDATE ccm.mail_lists SET next_attempt_at = now() + _lease WHERE list_id = r.list_id;
    n := n - 1;
    RETURN NEXT jsonb_build_object('kind', 'list', 'id', r.list_id, 'org_id', r.org_id, 'address', r.address,
      'active', r.status = 'active' AND r.domain_status <> 'suspended', 'delete', r.status = 'deleting',
      'unsupported', r.moderation <> 'none' OR cardinality(r.allowed_senders) > 0,
      'mailcow_alias_id', r.mailcow_alias_id,
      'goto', (SELECT to_jsonb(coalesce(array_agg(DISTINCT x ORDER BY x), '{}')) FROM (
                 SELECT m.address AS x FROM ccm.mail_list_members lm JOIN ccm.mailboxes m USING (mailbox_id)
                  WHERE lm.list_id = r.list_id AND m.status = 'active'
                 UNION SELECT unnest(ccm.mail_effective_targets(r.org_id, ARRAY(
                   SELECT lm.email FROM ccm.mail_list_members lm WHERE lm.list_id = r.list_id AND lm.email IS NOT NULL)))) g));
  END LOOP;
  IF n <= 0 THEN RETURN; END IF;
  -- 5. Widerrufene App-Passwörter, die in Mailcow noch existieren
  FOR r IN
    SELECT ap.*, m.address FROM ccm.mail_app_passwords ap JOIN ccm.mailboxes m USING (mailbox_id)
     WHERE ap.revoked_at IS NOT NULL AND ap.remote_deleted_at IS NULL AND ap.mailcow_id IS NOT NULL
       AND ap.next_attempt_at <= now()
     ORDER BY ap.next_attempt_at LIMIT n FOR UPDATE OF ap SKIP LOCKED
  LOOP
    UPDATE ccm.mail_app_passwords SET next_attempt_at = now() + _lease WHERE app_password_id = r.app_password_id;
    RETURN NEXT jsonb_build_object('kind', 'app_password', 'id', r.app_password_id, 'org_id', r.org_id,
                                   'mailcow_id', r.mailcow_id, 'address', r.address);
  END LOOP;
END $f$;

-- Ergebnis eines Abgleichs. _data (bei Erfolg): {"deleted": bool, "dkim_txt", "mailcow_alias_id", "forward_alias_id", "state"}
CREATE OR REPLACE FUNCTION ccm.mail_sync_done(_kind text, _id uuid, _ok boolean, _error text, _data jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE dd jsonb := coalesce(_data, '{}'::jsonb); del boolean := coalesce((_data->>'deleted')::boolean, false);
        err text := left(regexp_replace(coalesce(_error, 'error'), '[^a-z0-9_:.-]', '', 'gi'), 200);
        st text := coalesce(_data->>'state', 'synced');
BEGIN
  IF _kind = 'domain' THEN
    IF _ok THEN
      UPDATE ccm.mail_domains SET sync_state = 'synced', sync_attempts = 0, last_error = NULL, next_attempt_at = now(),
             mailcow_synced_at = CASE WHEN del THEN mailcow_synced_at ELSE now() END,
             dkim_txt = coalesce(dd->>'dkim_txt', dkim_txt), deleted_at = CASE WHEN del THEN now() END, updated_at = now()
       WHERE domain_id = _id;
    ELSE
      UPDATE ccm.mail_domains SET sync_state = 'error', sync_attempts = sync_attempts + 1, last_error = err,
             next_attempt_at = now() + least(interval '6 hours', interval '1 minute' * power(2, least(sync_attempts, 12)))
       WHERE domain_id = _id;
    END IF;
  ELSIF _kind = 'mailbox' THEN
    IF _ok THEN
      UPDATE ccm.mailboxes SET sync_state = 'synced', sync_attempts = 0, last_error = NULL, next_attempt_at = now(),
             mailcow_synced_at = now(), updated_at = now(),
             mailcow_forward_alias_id = CASE WHEN dd ? 'forward_alias_id' THEN (dd->>'forward_alias_id')::bigint
                                             ELSE mailcow_forward_alias_id END,
             status = CASE WHEN del THEN 'deleted' ELSE status END, deleted_at = CASE WHEN del THEN now() END,
             forward_to = CASE WHEN del THEN '{}' ELSE forward_to END
       WHERE mailbox_id = _id;
      IF del THEN
        DELETE FROM ccm.mailbox_members WHERE mailbox_id = _id;
        DELETE FROM ccm.mail_list_members WHERE mailbox_id = _id;
        UPDATE ccm.mail_app_passwords SET revoked_at = coalesce(revoked_at, now()), remote_deleted_at = now() WHERE mailbox_id = _id;
      END IF;
    ELSE
      UPDATE ccm.mailboxes SET sync_state = 'error', sync_attempts = sync_attempts + 1, last_error = err,
             next_attempt_at = now() + least(interval '6 hours', interval '1 minute' * power(2, least(sync_attempts, 12)))
       WHERE mailbox_id = _id;
    END IF;
  ELSIF _kind IN ('alias','list') THEN
    IF _ok THEN
      IF _kind = 'alias' THEN
        UPDATE ccm.mail_aliases SET sync_state = st, sync_attempts = 0, last_error = NULL, next_attempt_at = now(),
               mailcow_synced_at = now(), updated_at = now(),
               mailcow_alias_id = CASE WHEN dd ? 'mailcow_alias_id' THEN (dd->>'mailcow_alias_id')::bigint ELSE mailcow_alias_id END,
               status = CASE WHEN del THEN 'deleted' ELSE status END, deleted_at = CASE WHEN del THEN now() END
         WHERE alias_id = _id;
      ELSE
        UPDATE ccm.mail_lists SET sync_state = st, sync_attempts = 0,
               last_error = CASE WHEN st = 'unsupported' THEN 'list_processor_required' END, next_attempt_at = now(),
               mailcow_synced_at = now(), updated_at = now(),
               mailcow_alias_id = CASE WHEN dd ? 'mailcow_alias_id' THEN (dd->>'mailcow_alias_id')::bigint ELSE mailcow_alias_id END,
               status = CASE WHEN del THEN 'deleted' ELSE status END, deleted_at = CASE WHEN del THEN now() END
         WHERE list_id = _id;
      END IF;
    ELSIF _kind = 'alias' THEN
      UPDATE ccm.mail_aliases SET sync_state = 'error', sync_attempts = sync_attempts + 1, last_error = err,
             next_attempt_at = now() + least(interval '6 hours', interval '1 minute' * power(2, least(sync_attempts, 12)))
       WHERE alias_id = _id;
    ELSE
      UPDATE ccm.mail_lists SET sync_state = 'error', sync_attempts = sync_attempts + 1, last_error = err,
             next_attempt_at = now() + least(interval '6 hours', interval '1 minute' * power(2, least(sync_attempts, 12)))
       WHERE list_id = _id;
    END IF;
  ELSIF _kind = 'app_password' THEN
    IF _ok THEN
      UPDATE ccm.mail_app_passwords SET remote_deleted_at = now(), last_error = NULL WHERE app_password_id = _id;
    ELSE
      UPDATE ccm.mail_app_passwords SET last_error = err, next_attempt_at = now() + interval '15 minutes' WHERE app_password_id = _id;
    END IF;
  ELSE
    PERFORM ccm.fail('invalid');
  END IF;
END $f$;

-- Speicherverbrauch aus Mailcow übernehmen: [{"address": "...", "used_bytes": n}]
CREATE OR REPLACE FUNCTION ccm.mail_usage_update(_items jsonb) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k int;
BEGIN
  UPDATE ccm.mailboxes m SET used_bytes = greatest(x.used_bytes, 0), usage_at = now()
    FROM jsonb_to_recordset(coalesce(_items, '[]'::jsonb)) AS x(address text, used_bytes bigint)
   WHERE m.address = lower(x.address) AND m.status <> 'deleted' AND x.used_bytes IS NOT NULL;
  GET DIAGNOSTICS k = ROW_COUNT;
  RETURN k;
END $f$;

-- Aufräumen: unbestätigte Domain-Ansprüche nach 14 Tagen entfernen (Domain ist dann wieder frei)
CREATE OR REPLACE FUNCTION ccm.mail_housekeeping() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k int := 0; g record;
BEGIN
  FOR g IN
    DELETE FROM ccm.mail_domains d WHERE d.status = 'pending_dns' AND d.created_at < now() - interval '14 days'
       AND NOT EXISTS (SELECT 1 FROM ccm.mailboxes m WHERE m.domain_id = d.domain_id)
       AND NOT EXISTS (SELECT 1 FROM ccm.mail_aliases a WHERE a.domain_id = d.domain_id)
       AND NOT EXISTS (SELECT 1 FROM ccm.mail_lists l WHERE l.domain_id = d.domain_id)
    RETURNING d.org_id, d.domain_id
  LOOP
    PERFORM ccm.log(g.org_id, NULL, 'system', 'domain.claim_expired', 'domain', g.domain_id::text, '{}'::jsonb, NULL);
    k := k + 1;
  END LOOP;
  RETURN k;
END $f$;

-- =====================================================================================================
-- Rechte auf Tabellen und Funktionen
-- =====================================================================================================
REVOKE ALL ON ccm.mail_domain_blocklist FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON ccm.mail_settings TO ccm_app;
GRANT SELECT, DELETE ON ccm.mail_domains TO ccm_app;                 -- anlegen/bestätigen nur über Funktionen
GRANT UPDATE (dmarc_policy, dmarc_rua, mta_sts, tls_rpt, delete_after, sync_state, next_attempt_at, updated_at)
  ON ccm.mail_domains TO ccm_app;
GRANT SELECT, DELETE ON ccm.mail_domain_checks TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.mailboxes TO ccm_app;
GRANT UPDATE (display_name, quota_bytes, status, forward_to, forward_keep_copy, sync_state, next_attempt_at, delete_after,
              updated_at) ON ccm.mailboxes TO ccm_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ccm.mailbox_members, ccm.mail_list_members TO ccm_app;
GRANT SELECT, INSERT, DELETE ON ccm.mail_aliases, ccm.mail_lists TO ccm_app;
GRANT UPDATE (target_mailbox_ids, target_addresses, description, status, sync_state, next_attempt_at, updated_at)
  ON ccm.mail_aliases TO ccm_app;
GRANT UPDATE (display_name, moderation, allowed_senders, status, sync_state, next_attempt_at, updated_at) ON ccm.mail_lists TO ccm_app;
GRANT SELECT, INSERT ON ccm.mail_app_passwords TO ccm_app;
GRANT UPDATE (mailcow_id, revoked_at, remote_deleted_at, next_attempt_at, last_error) ON ccm.mail_app_passwords TO ccm_app;

REVOKE ALL ON FUNCTION ccm.mail_address_guard(), ccm.mail_domain_blocked(text), ccm.mail_domain_conflict(text, text),
  ccm.mail_domain_claim(text, uuid, text, text, text), ccm.mail_domain_mark_verified(text, uuid, text),
  ccm.mail_domain_record_check(text, uuid, uuid, text, text, jsonb, boolean), ccm.mail_domain_suspend(text, text, boolean, text),
  ccm.mail_domain_set_marketing_records(text, text, jsonb), ccm.mail_storage(text, bigint), ccm.mail_effective_targets(text, text[]),
  ccm.mail_sync_claim(int, interval), ccm.mail_sync_done(text, uuid, boolean, text, jsonb), ccm.mail_usage_update(jsonb),
  ccm.mail_housekeeping()
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.mail_domain_claim(text, uuid, text, text, text), ccm.mail_domain_mark_verified(text, uuid, text),
  ccm.mail_domain_record_check(text, uuid, uuid, text, text, jsonb, boolean), ccm.mail_storage(text, bigint),
  ccm.mail_effective_targets(text, text[])
TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.mail_sync_claim(int, interval), ccm.mail_sync_done(text, uuid, boolean, text, jsonb),
  ccm.mail_usage_update(jsonb), ccm.mail_housekeeping()
TO ccm_worker;
RESET ROLE;
