-- RyhCC Mail – Strang Organisation: Einladungen (Ryh Identity), Mitglieder und Rollen, Branding/Sprache/Zeitzone,
-- Tarife und Kontingente, Abrechnungs-Ausgang für RyhPay, Änderungsanträge an den Betreiber, Sitzungsverwaltung.
--
-- Grundregeln bleiben: Benutzer werden nur über (issuer, subject) zugeordnet. Eine Einladung bindet eine Identität nur,
-- wenn das ID-Token die eingeladene Adresse als bestätigt ausweist (email_verified = true) und – falls die Organisation
-- einer Zitadel-Organisation zugeordnet ist – der Benutzer zu dieser Organisation gehört (resourceowner:id).
-- Fehler: ccm.fail('<code>', jsonb). Anmeldefunktionen geben Fehler als {"error": "<code>"} zurück (statt zu werfen),
-- damit Protokolleinträge und ausstehende Identitäten erhalten bleiben.
SET search_path = '';
SET ROLE ccm_owner;

-- =====================================================================================================
-- Sprache: 'de' zusätzlich zu 'en' und 'vi'
-- =====================================================================================================
ALTER TABLE ccm.orgs DROP CONSTRAINT IF EXISTS orgs_default_locale_check;
ALTER TABLE ccm.orgs ADD CONSTRAINT orgs_default_locale_check CHECK (default_locale IN ('en','de','vi'));
ALTER TABLE ccm.users DROP CONSTRAINT IF EXISTS users_locale_check;
ALTER TABLE ccm.users ADD CONSTRAINT users_locale_check CHECK (locale IN ('en','de','vi'));

CREATE OR REPLACE FUNCTION ccm.set_my_locale(_user uuid, _locale text) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  UPDATE ccm.users SET locale = _locale WHERE user_id = _user AND _locale IN ('en','de','vi') $f$;

-- =====================================================================================================
-- Organisation: Branding, Zeitzone, Impressumsangaben, Marketing-Freigabe (nur Betreiber)
-- =====================================================================================================
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS secondary_color text CHECK (secondary_color ~ '^#[0-9a-fA-F]{6}$');
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS timezone text NOT NULL DEFAULT 'Asia/Ho_Chi_Minh'
  CHECK (length(timezone) <= 64 AND timezone ~ '^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$');
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS legal_email text
  CHECK (length(legal_email) <= 254 AND legal_email = lower(legal_email) AND legal_email ~ '^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$');
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS legal_website text
  CHECK (length(legal_website) <= 200 AND legal_website ~ '^https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/[^\s<>"]*)?$');
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS legal_register text CHECK (length(legal_register) <= 200);
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS marketing_approved_by text;
ALTER TABLE ccm.orgs ADD COLUMN IF NOT EXISTS marketing_approved_at timestamptz;
GRANT UPDATE (secondary_color, timezone, legal_name, legal_address, legal_email, legal_website, legal_register) ON ccm.orgs TO ccm_app;

-- =====================================================================================================
-- Tarife und Kontingente (NULL = unbegrenzt)
-- =====================================================================================================
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS price_ref text CHECK (length(price_ref) <= 100);   -- Preis-ID in RyhPay
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS max_members int CHECK (max_members > 0);
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS max_contacts int CHECK (max_contacts >= 0);
ALTER TABLE ccm.plans ADD COLUMN IF NOT EXISTS storage_bytes bigint CHECK (storage_bytes >= 0);
UPDATE ccm.plans SET max_members = 25, max_contacts = 10000, storage_bytes = 5368709120
 WHERE plan_id = 'pilot' AND max_members IS NULL AND max_contacts IS NULL AND storage_bytes IS NULL;

-- =====================================================================================================
-- Einladungen
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.invitations (
  invitation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  email_norm text NOT NULL CHECK (length(email_norm) <= 254 AND email_norm = lower(btrim(email_norm))
                                  AND email_norm ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
  role text NOT NULL CHECK (role IN ('owner','admin','sender','viewer')),
  token_hash bytea NOT NULL UNIQUE,         -- sha256 des Einladungstokens; das Token selbst wird nie gespeichert
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','revoked','expired')),
  created_by uuid, created_by_label text,   -- Benutzer oder 'operator'
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
  accepted_by uuid REFERENCES ccm.users(user_id), accepted_at timestamptz,
  revoked_at timestamptz);
CREATE UNIQUE INDEX IF NOT EXISTS invitations_one_pending ON ccm.invitations(org_id, email_norm) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS invitations_org ON ccm.invitations(org_id, created_at DESC);

-- Anmeldevorgang merkt sich das Einladungstoken (Hash) bis zum Rücksprung
ALTER TABLE ccm.login_flows ADD COLUMN IF NOT EXISTS invite_hash bytea;

-- Identität, die sich angemeldet hat, aber (noch) keine Mitgliedschaft hat. 15 Minuten, nur für die Annahme einer Einladung.
CREATE TABLE IF NOT EXISTS ccm.pending_identities (
  token_hash bytea PRIMARY KEY,
  identity_issuer text NOT NULL,
  identity_subject text NOT NULL,
  email_norm text,
  email_verified boolean NOT NULL DEFAULT false,
  identity_org text,
  display_name text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '15 minutes');

-- =====================================================================================================
-- Änderungsanträge an den Betreiber (Absender, Tarif, Löschung der Organisation)
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.change_requests (
  request_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  kind text NOT NULL CHECK (kind IN ('sender_change','plan_change','org_deletion')),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (octet_length(payload::text) <= 4000),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','applied','rejected','cancelled')),
  requested_by uuid, requested_at timestamptz NOT NULL DEFAULT now(),
  decided_by text, decided_at timestamptz, decision_note text CHECK (length(decision_note) <= 500));
CREATE UNIQUE INDEX IF NOT EXISTS change_requests_one_pending ON ccm.change_requests(org_id, kind) WHERE status = 'pending';

-- =====================================================================================================
-- Abrechnungs-Ausgang (RyhPay): ein Ereignis je Organisation, Monat und Art; Export nur durch den Betreiber
-- =====================================================================================================
CREATE TABLE IF NOT EXISTS ccm.billing_events (
  event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  period date NOT NULL CHECK (period = date_trunc('month', period)::date),   -- erster Tag des Monats (UTC)
  kind text NOT NULL CHECK (kind IN ('emails_sent')),
  quantity bigint NOT NULL CHECK (quantity >= 0),
  plan_id text, price_ref text, billing_ref text,
  idempotency_key text NOT NULL UNIQUE,     -- '<org>:<YYYY-MM>:<kind>'
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','exported','acked')),
  created_at timestamptz NOT NULL DEFAULT now(), exported_at timestamptz, acked_at timestamptz,
  UNIQUE (org_id, period, kind));

-- ---------- RLS für die neuen Tabellen ----------
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['invitations','change_requests','billing_events'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;
-- ausstehende Identitäten: kein Mandant, nur Funktionen
ALTER TABLE ccm.pending_identities ENABLE ROW LEVEL SECURITY;
ALTER TABLE ccm.pending_identities FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS system ON ccm.pending_identities;
CREATE POLICY system ON ccm.pending_identities TO ccm_owner USING (true) WITH CHECK (true);

-- Lesen im Mandantenkontext; Schreiben nur über Funktionen. Token-Hash nie an die API.
GRANT SELECT (invitation_id, org_id, email_norm, role, status, created_by, created_by_label, created_at, expires_at,
              accepted_by, accepted_at, revoked_at) ON ccm.invitations TO ccm_app;
GRANT SELECT ON ccm.change_requests, ccm.billing_events TO ccm_app;

-- Neue Rechte: Datenexport und Löschantrag nur für owner
INSERT INTO ccm.role_permissions(role, permission) VALUES ('owner', 'org.export'), ('owner', 'org.delete')
ON CONFLICT DO NOTHING;

-- =====================================================================================================
-- Kontingente: gemeinsame Prüfung für alle Stränge
--   ccm.quota_check(_org text, _kind text, _adding int DEFAULT 1) -> jsonb
--   {"kind", "limit" (null = unbegrenzt), "used", "adding", "allowed"}
--   _kind: 'members' (aktive Mitglieder + offene Einladungen), 'contacts', 'storage_bytes' (Anhänge), 'emails_month'
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.quota_check(_org text, _kind text, _adding int DEFAULT 1)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE p ccm.plans; lim bigint; used bigint;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT pl.* INTO p FROM ccm.orgs o JOIN ccm.plans pl ON pl.plan_id = o.plan_id WHERE o.org_id = _org;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _kind = 'members' THEN
    lim := p.max_members;
    SELECT (SELECT count(*) FROM ccm.memberships m WHERE m.org_id = _org AND m.status = 'active')
         + (SELECT count(*) FROM ccm.invitations i WHERE i.org_id = _org AND i.status = 'pending' AND i.expires_at > now())
      INTO used;
  ELSIF _kind = 'contacts' THEN
    lim := p.max_contacts;
    SELECT count(*) INTO used FROM ccm.contacts c WHERE c.org_id = _org;
  ELSIF _kind = 'storage_bytes' THEN
    lim := p.storage_bytes;
    SELECT coalesce(sum(a.size), 0) INTO used FROM ccm.attachments a WHERE a.org_id = _org;
  ELSIF _kind = 'emails_month' THEN
    lim := p.monthly_cap;
    used := ccm.usage_since(_org, date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC');
  ELSE
    PERFORM ccm.fail('invalid', jsonb_build_object('fields', jsonb_build_object('kind', 'invalid')));
  END IF;
  RETURN jsonb_build_object('kind', _kind, 'limit', lim, 'used', used, 'adding', _adding,
                            'allowed', lim IS NULL OR used + greatest(_adding, 0) <= lim);
END $f$;

-- =====================================================================================================
-- Einladungen: Regeln und Bindung
-- =====================================================================================================
-- Grund, warum eine Identität diese Einladung NICHT annehmen darf (NULL = darf)
CREATE OR REPLACE FUNCTION ccm.invite_reject_reason(_inv ccm.invitations, _email text, _verified boolean, _identity_org text)
RETURNS text LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE o ccm.orgs;
BEGIN
  IF _inv.invitation_id IS NULL THEN RETURN 'invite_invalid'; END IF;
  IF _inv.status = 'accepted' THEN RETURN 'invite_used'; END IF;
  IF _inv.status = 'expired' OR (_inv.status = 'pending' AND _inv.expires_at <= now()) THEN RETURN 'invite_expired'; END IF;
  IF _inv.status <> 'pending' THEN RETURN 'invite_invalid'; END IF;
  SELECT * INTO o FROM ccm.orgs WHERE org_id = _inv.org_id;
  IF o.status NOT IN ('onboarding','active','paused') THEN RETURN 'invite_invalid'; END IF;
  IF _verified IS DISTINCT FROM true THEN RETURN 'invite_email_unverified'; END IF;
  IF _email IS NULL OR lower(btrim(_email)) <> _inv.email_norm THEN RETURN 'invite_email_mismatch'; END IF;
  IF o.identity_org_id IS NOT NULL AND _identity_org IS DISTINCT FROM o.identity_org_id THEN RETURN 'invite_org_mismatch'; END IF;
  RETURN NULL;
END $f$;

-- Bindet die Identität an die Einladung (legt Benutzer und Mitgliedschaft an). Nur intern (Anmeldung, Annahme).
-- -> {"org_id", "user_id", "role"} oder {"error": "<code>"}
CREATE OR REPLACE FUNCTION ccm.invite_bind(_invite_hash bytea, _issuer text, _subject text, _email text, _verified boolean,
                                           _name text, _identity_org text, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE inv ccm.invitations; reason text; u ccm.users; m ccm.memberships; mx int; n int;
BEGIN
  SELECT * INTO inv FROM ccm.invitations WHERE token_hash = _invite_hash FOR UPDATE;
  reason := ccm.invite_reject_reason(inv, _email, _verified, _identity_org);
  IF reason IS NOT NULL THEN
    PERFORM ccm.log(inv.org_id, NULL, 'identity', 'invite.rejected', 'invitation', inv.invitation_id::text,
                    jsonb_build_object('reason', reason), _ip);
    RETURN jsonb_build_object('error', reason);
  END IF;
  PERFORM 1 FROM ccm.orgs WHERE org_id = inv.org_id FOR UPDATE;   -- Mitgliederzahl je Organisation serialisieren
  SELECT * INTO u FROM ccm.users WHERE identity_issuer = _issuer AND identity_subject = _subject;
  IF FOUND AND u.status <> 'active' THEN
    PERFORM ccm.log(inv.org_id, u.user_id, NULL, 'invite.rejected', 'invitation', inv.invitation_id::text,
                    jsonb_build_object('reason', 'account_disabled'), _ip);
    RETURN jsonb_build_object('error', 'account_disabled');
  END IF;
  IF FOUND THEN
    SELECT * INTO m FROM ccm.memberships WHERE org_id = inv.org_id AND user_id = u.user_id;
  END IF;
  IF m.status IS DISTINCT FROM 'active' THEN
    SELECT p.max_members INTO mx FROM ccm.orgs o JOIN ccm.plans p USING (plan_id) WHERE o.org_id = inv.org_id;
    SELECT count(*) INTO n FROM ccm.memberships WHERE org_id = inv.org_id AND status = 'active';
    IF mx IS NOT NULL AND n >= mx THEN
      PERFORM ccm.log(inv.org_id, u.user_id, 'identity', 'invite.rejected', 'invitation', inv.invitation_id::text,
                      jsonb_build_object('reason', 'limit_reached'), _ip);
      RETURN jsonb_build_object('error', 'limit_reached');
    END IF;
  END IF;
  IF u.user_id IS NULL THEN
    INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
    VALUES (_issuer, _subject, lower(btrim(_email)), left(coalesce(_name, ''), 120)) RETURNING * INTO u;
  END IF;
  IF m.user_id IS NULL THEN
    INSERT INTO ccm.memberships(org_id, user_id, role, granted_by)
    VALUES (inv.org_id, u.user_id, inv.role, 'invitation:' || inv.invitation_id);
  ELSIF m.status <> 'active' THEN
    UPDATE ccm.memberships SET role = inv.role, status = 'active', granted_by = 'invitation:' || inv.invitation_id, granted_at = now()
     WHERE org_id = inv.org_id AND user_id = u.user_id;
  END IF;   -- aktive Mitgliedschaft bleibt unverändert (keine stille Rollenänderung)
  UPDATE ccm.invitations SET status = 'accepted', accepted_by = u.user_id, accepted_at = now() WHERE invitation_id = inv.invitation_id;
  PERFORM ccm.log(inv.org_id, u.user_id, NULL, 'invite.accepted', 'invitation', inv.invitation_id::text,
                  jsonb_build_object('role', coalesce(CASE WHEN m.status = 'active' THEN m.role END, inv.role)), _ip);
  RETURN jsonb_build_object('org_id', inv.org_id, 'user_id', u.user_id, 'role', inv.role);
END $f$;

-- Anmeldung beginnen, mit optionalem Einladungstoken (Hash)
CREATE OR REPLACE FUNCTION ccm.login_begin_v2(_state_hash bytea, _nonce text, _verifier text, _return_to text, _invite_hash bytea)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  PERFORM ccm.login_begin(_state_hash, _nonce, _verifier, _return_to);
  UPDATE ccm.login_flows SET invite_hash = _invite_hash WHERE state_hash = _state_hash;
END $f$;

CREATE OR REPLACE FUNCTION ccm.login_take_v2(_state_hash bytea)
RETURNS TABLE(nonce text, code_verifier text, return_to text, invite_hash bytea)
LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.login_flows f WHERE f.state_hash = _state_hash AND f.expires_at >= now()
  RETURNING f.nonce, f.code_verifier, f.return_to, f.invite_hash $f$;

-- Wie ccm.login_complete, zusätzlich:
--   * _invite_hash gesetzt und Einladung gültig (Regeln in ccm.invite_reject_reason) -> Mitgliedschaft anlegen,
--     Sitzung in der einladenden Organisation
--   * keine Mitgliedschaft und _pending_hash gesetzt -> ausstehende Identität (15 min) für POST /api/invitations/{t}/accept
--   * Fehler werden zurückgegeben statt geworfen: {"error": "<code>", "pending": bool}
-- Erfolg: {"user_id", "org_id", "invite": null | "accepted" | "<Fehlercode der Einladung>"}
CREATE OR REPLACE FUNCTION ccm.login_complete_v2(_issuer text, _subject text, _email text, _email_verified boolean, _name text,
                                                 _identity_org text, _invite_hash bytea, _token_hash bytea, _pending_hash bytea,
                                                 _ttl interval, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE u ccm.users; org text; inv jsonb; pref text; err text;
BEGIN
  IF _invite_hash IS NOT NULL THEN
    inv := ccm.invite_bind(_invite_hash, _issuer, _subject, _email, _email_verified, _name, _identity_org, _ip);
    pref := inv->>'org_id';
  END IF;
  SELECT * INTO u FROM ccm.users WHERE identity_issuer = _issuer AND identity_subject = _subject;
  IF FOUND AND u.status <> 'active' THEN
    RETURN jsonb_build_object('error', 'account_disabled', 'pending', false);
  END IF;
  IF FOUND THEN
    SELECT m.org_id INTO org FROM ccm.memberships m JOIN ccm.orgs o USING (org_id)
     WHERE m.user_id = u.user_id AND m.status = 'active' AND o.status IN ('onboarding','active','paused')
     ORDER BY (m.org_id IS NOT DISTINCT FROM pref) DESC, (o.identity_org_id IS NOT DISTINCT FROM _identity_org) DESC, m.granted_at
     LIMIT 1;
  END IF;
  IF org IS NULL THEN
    err := coalesce(inv->>'error', 'no_membership');
    PERFORM ccm.log(NULL, NULL, 'identity', CASE WHEN u.user_id IS NULL THEN 'login.unknown_user' ELSE 'login.no_membership' END,
                    NULL, NULL, jsonb_build_object('identity_org', _identity_org, 'reason', err), _ip);
    IF _pending_hash IS NOT NULL THEN
      DELETE FROM ccm.pending_identities WHERE expires_at < now();
      INSERT INTO ccm.pending_identities(token_hash, identity_issuer, identity_subject, email_norm, email_verified, identity_org, display_name)
      VALUES (_pending_hash, _issuer, _subject, lower(btrim(_email)), coalesce(_email_verified, false), _identity_org,
              left(coalesce(_name, ''), 120));
    END IF;
    RETURN jsonb_build_object('error', err, 'pending', _pending_hash IS NOT NULL);
  END IF;
  UPDATE ccm.users SET email_norm = lower(btrim(_email)), display_name = left(coalesce(_name, ''), 120), last_login = now()
   WHERE user_id = u.user_id;
  DELETE FROM ccm.sessions WHERE expires_at < now();
  INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at, ip_prefix) VALUES (_token_hash, u.user_id, org, now() + _ttl, _ip);
  PERFORM ccm.log(org, u.user_id, NULL, 'login', NULL, NULL, '{}'::jsonb, _ip);
  RETURN jsonb_build_object('user_id', u.user_id, 'org_id', org,
                            'invite', CASE WHEN inv IS NULL THEN NULL WHEN inv ? 'error' THEN inv->>'error' ELSE 'accepted' END);
END $f$;

-- Annahme mit ausstehender Identität (Cookie __Host-ccm-pending). Erfolg: Sitzung in der einladenden Organisation.
CREATE OR REPLACE FUNCTION ccm.invite_accept_pending(_invite_hash bytea, _pending_hash bytea, _token_hash bytea, _ttl interval, _ip inet)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE p ccm.pending_identities; r jsonb;
BEGIN
  SELECT * INTO p FROM ccm.pending_identities WHERE token_hash = _pending_hash AND expires_at > now() FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('error', 'unauthenticated'); END IF;
  r := ccm.invite_bind(_invite_hash, p.identity_issuer, p.identity_subject, p.email_norm, p.email_verified, p.display_name,
                       p.identity_org, _ip);
  IF r ? 'error' THEN RETURN r; END IF;
  DELETE FROM ccm.pending_identities WHERE token_hash = _pending_hash;
  UPDATE ccm.users SET last_login = now() WHERE user_id = (r->>'user_id')::uuid;
  INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at, ip_prefix)
  VALUES (_token_hash, (r->>'user_id')::uuid, r->>'org_id', now() + _ttl, _ip);
  PERFORM ccm.log(r->>'org_id', (r->>'user_id')::uuid, NULL, 'login', NULL, NULL, jsonb_build_object('via', 'invitation'), _ip);
  RETURN r;
END $f$;

-- Öffentliche Angaben zu einer Einladung (Landeseite). Adresse nur maskiert.
CREATE OR REPLACE FUNCTION ccm.invite_info(_invite_hash bytea)
RETURNS TABLE(org_id text, org_display_name text, has_logo boolean, primary_color text, default_locale text, role text,
              state text, expires_at timestamptz, email_hint text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT o.org_id, o.display_name, o.logo_png IS NOT NULL, o.primary_color, o.default_locale, i.role,
         CASE WHEN o.status NOT IN ('onboarding','active','paused') THEN 'revoked'
              WHEN i.status = 'pending' AND i.expires_at <= now() THEN 'expired'
              WHEN i.status = 'pending' THEN 'valid'
              WHEN i.status = 'accepted' THEN 'used' ELSE i.status END,
         i.expires_at,
         left(split_part(i.email_norm, '@', 1), 1) || '***@' || split_part(i.email_norm, '@', 2)
    FROM ccm.invitations i JOIN ccm.orgs o USING (org_id) WHERE i.token_hash = _invite_hash $f$;

-- Rolle des Handelnden in der Organisation (aktive Mitgliedschaft, aktives Konto)
CREATE OR REPLACE FUNCTION ccm.actor_role(_org text, _actor uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT m.role FROM ccm.memberships m JOIN ccm.users u USING (user_id)
   WHERE m.org_id = _org AND m.user_id = _actor AND m.status = 'active' AND u.status = 'active' $f$;

-- Einladung anlegen. _actor NULL = Betreiber (nur ohne ccm_app, z. B. deploy/ops/invite.sh).
CREATE OR REPLACE FUNCTION ccm.invite_create(_org text, _actor uuid, _email text, _role text, _token_hash bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text; q jsonb; e text := lower(btrim(coalesce(_email, ''))); inv ccm.invitations;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _actor IS NULL THEN
    IF session_user = 'ccm_app' THEN PERFORM ccm.fail('forbidden'); END IF;
    ar := 'owner';
  ELSE
    ar := ccm.actor_role(_org, _actor);
  END IF;
  IF ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _role IS NULL OR _role NOT IN ('owner','admin','sender','viewer') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"role": "invalid"}}');
  END IF;
  IF ar = 'admin' AND _role = 'owner' THEN PERFORM ccm.fail('forbidden', '{"reason": "admin_cannot_manage_owner"}'); END IF;
  IF length(e) > 254 OR e !~ '^[a-z0-9._%+''-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$' THEN
    PERFORM ccm.fail('invalid', '{"fields": {"email": "invalid"}}');
  END IF;
  PERFORM 1 FROM ccm.orgs WHERE org_id = _org FOR UPDATE;
  -- abgelaufene offene Einladungen derselben Adresse zählen nicht mehr
  UPDATE ccm.invitations SET status = 'expired' WHERE org_id = _org AND email_norm = e AND status = 'pending' AND expires_at <= now();
  IF EXISTS (SELECT 1 FROM ccm.invitations WHERE org_id = _org AND email_norm = e AND status = 'pending') THEN
    PERFORM ccm.fail('invite_exists');
  END IF;
  q := ccm.quota_check(_org, 'members', 1);
  IF NOT (q->>'allowed')::boolean THEN PERFORM ccm.fail('limit_reached', q); END IF;
  INSERT INTO ccm.invitations(org_id, email_norm, role, token_hash, created_by, created_by_label)
  VALUES (_org, e, _role, _token_hash, _actor, CASE WHEN _actor IS NULL THEN 'operator' END) RETURNING * INTO inv;
  IF _actor IS NULL THEN
    PERFORM ccm.log(_org, NULL, 'operator', 'invite.created', 'invitation', inv.invitation_id::text,
                    jsonb_build_object('role', _role), NULL);
  END IF;
  RETURN jsonb_build_object('invitation_id', inv.invitation_id, 'role', inv.role, 'expires_at', inv.expires_at);
END $f$;

-- Neues Token und neue Frist (7 Tage) für offene oder abgelaufene Einladungen
CREATE OR REPLACE FUNCTION ccm.invite_renew(_org text, _actor uuid, _id uuid, _token_hash bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); inv ccm.invitations; q jsonb;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO inv FROM ccm.invitations WHERE org_id = _org AND invitation_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF ar = 'admin' AND inv.role = 'owner' THEN PERFORM ccm.fail('forbidden', '{"reason": "admin_cannot_manage_owner"}'); END IF;
  IF inv.status NOT IN ('pending','expired') THEN PERFORM ccm.fail('invite_not_open'); END IF;
  IF inv.status = 'expired' OR inv.expires_at <= now() THEN
    PERFORM 1 FROM ccm.orgs WHERE org_id = _org FOR UPDATE;
    IF EXISTS (SELECT 1 FROM ccm.invitations WHERE org_id = _org AND email_norm = inv.email_norm AND status = 'pending'
                                               AND expires_at > now() AND invitation_id <> _id) THEN
      PERFORM ccm.fail('invite_exists');
    END IF;
    q := ccm.quota_check(_org, 'members', 1);
    IF NOT (q->>'allowed')::boolean THEN PERFORM ccm.fail('limit_reached', q); END IF;
  END IF;
  UPDATE ccm.invitations SET token_hash = _token_hash, status = 'pending', expires_at = now() + interval '7 days'
   WHERE invitation_id = _id RETURNING * INTO inv;
  RETURN jsonb_build_object('invitation_id', inv.invitation_id, 'role', inv.role, 'expires_at', inv.expires_at);
END $f$;

CREATE OR REPLACE FUNCTION ccm.invite_revoke(_org text, _actor uuid, _id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); inv ccm.invitations;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO inv FROM ccm.invitations WHERE org_id = _org AND invitation_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF ar = 'admin' AND inv.role = 'owner' THEN PERFORM ccm.fail('forbidden', '{"reason": "admin_cannot_manage_owner"}'); END IF;
  IF inv.status NOT IN ('pending','expired') THEN PERFORM ccm.fail('invite_not_open'); END IF;
  UPDATE ccm.invitations SET status = 'revoked', revoked_at = now() WHERE invitation_id = _id;
END $f$;

-- =====================================================================================================
-- Mitglieder: Rolle, (de)aktivieren, entfernen, Sitzungen beenden
-- Regeln: nur owner/admin; admin ändert keine owner und vergibt keine owner-Rolle; der letzte aktive owner bleibt.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.member_guard(_org text, _actor uuid, _user uuid, _new_role text, _new_status text, _remove boolean)
RETURNS ccm.memberships LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); m ccm.memberships; others int;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  -- alle owner-Zeilen sperren: zwei gleichzeitige Herabstufungen dürfen den letzten owner nicht entfernen
  PERFORM 1 FROM ccm.memberships WHERE org_id = _org AND role = 'owner' FOR UPDATE;
  SELECT * INTO m FROM ccm.memberships WHERE org_id = _org AND user_id = _user FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF _new_role IS NOT NULL AND _new_role NOT IN ('owner','admin','sender','viewer') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"role": "invalid"}}');
  END IF;
  IF _new_status IS NOT NULL AND _new_status NOT IN ('active','disabled') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"status": "invalid"}}');
  END IF;
  IF ar = 'admin' AND (m.role = 'owner' OR _new_role = 'owner') THEN
    PERFORM ccm.fail('forbidden', '{"reason": "admin_cannot_manage_owner"}');
  END IF;
  IF m.role = 'owner' AND m.status = 'active'
     AND (_remove OR coalesce(_new_role, 'owner') <> 'owner' OR coalesce(_new_status, 'active') <> 'active') THEN
    SELECT count(*) INTO others FROM ccm.memberships x JOIN ccm.users u USING (user_id)
     WHERE x.org_id = _org AND x.role = 'owner' AND x.status = 'active' AND u.status = 'active' AND x.user_id <> _user;
    IF others = 0 THEN PERFORM ccm.fail('last_owner'); END IF;
  END IF;
  RETURN m;
END $f$;

CREATE OR REPLACE FUNCTION ccm.member_change(_org text, _actor uuid, _user uuid, _role text, _status text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.memberships := ccm.member_guard(_org, _actor, _user, _role, _status, false); n int := 0;
BEGIN
  UPDATE ccm.memberships SET role = coalesce(_role, role), status = coalesce(_status, status) WHERE org_id = _org AND user_id = _user;
  IF coalesce(_status, m.status) = 'disabled' THEN
    DELETE FROM ccm.sessions WHERE org_id = _org AND user_id = _user;
    GET DIAGNOSTICS n = ROW_COUNT;
  END IF;
  RETURN jsonb_build_object('old_role', m.role, 'role', coalesce(_role, m.role), 'old_status', m.status,
                            'status', coalesce(_status, m.status), 'sessions_revoked', n);
END $f$;

CREATE OR REPLACE FUNCTION ccm.member_remove(_org text, _actor uuid, _user uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE m ccm.memberships := ccm.member_guard(_org, _actor, _user, NULL, NULL, true); n int;
BEGIN
  DELETE FROM ccm.sessions WHERE org_id = _org AND user_id = _user;
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM ccm.memberships WHERE org_id = _org AND user_id = _user;
  RETURN jsonb_build_object('old_role', m.role, 'sessions_revoked', n);
END $f$;

CREATE OR REPLACE FUNCTION ccm.member_revoke_sessions(_org text, _actor uuid, _user uuid)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int;
BEGIN
  PERFORM ccm.member_guard(_org, _actor, _user, NULL, NULL, false);
  DELETE FROM ccm.sessions WHERE org_id = _org AND user_id = _user;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Eigene Sitzungen (Benutzer aus der aktuellen Sitzung, nie aus Parametern)
-- session_id = erste 16 Byte von sha256(token_hash), hex – nicht umkehrbar, nicht als Anmeldung nutzbar
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.session_public_id(_token_hash bytea) RETURNS text LANGUAGE sql IMMUTABLE SET search_path = '' AS $f$
  SELECT encode(substring(public.digest(_token_hash, 'sha256') FROM 1 FOR 16), 'hex') $f$;

CREATE OR REPLACE FUNCTION ccm.my_sessions(_current bytea)
RETURNS TABLE(session_id text, org_id text, org_name text, created_at timestamptz, last_seen timestamptz, expires_at timestamptz,
              ip_prefix inet, is_current boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT ccm.session_public_id(s.token_hash), s.org_id, o.display_name, s.created_at, s.last_seen, s.expires_at, s.ip_prefix,
         s.token_hash = _current
    FROM ccm.sessions s JOIN ccm.orgs o USING (org_id)
   WHERE s.user_id = (SELECT c.user_id FROM ccm.sessions c WHERE c.token_hash = _current AND c.expires_at > now())
     AND s.expires_at > now() AND s.last_seen > now() - interval '2 hours'
   ORDER BY s.last_seen DESC $f$;

-- _sid NULL: alle anderen Sitzungen; sonst genau diese (nie die aktuelle)
CREATE OR REPLACE FUNCTION ccm.my_sessions_revoke(_current bytea, _sid text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE uid uuid; n int;
BEGIN
  SELECT user_id INTO uid FROM ccm.sessions WHERE token_hash = _current AND expires_at > now();
  IF uid IS NULL THEN PERFORM ccm.fail('unauthenticated'); END IF;
  DELETE FROM ccm.sessions WHERE user_id = uid AND token_hash <> _current
     AND (_sid IS NULL OR ccm.session_public_id(token_hash) = _sid);
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- =====================================================================================================
-- Änderungsanträge
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.change_request_create(_org text, _actor uuid, _kind text, _payload jsonb)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); id uuid;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _kind = 'org_deletion' AND ar <> 'owner' THEN PERFORM ccm.fail('forbidden'); END IF;
  IF _kind IS NULL OR _kind NOT IN ('sender_change','plan_change','org_deletion') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"kind": "invalid"}}');
  END IF;
  IF _kind = 'plan_change' AND NOT EXISTS (SELECT 1 FROM ccm.plans WHERE plan_id = _payload->>'plan_id') THEN
    PERFORM ccm.fail('invalid', '{"fields": {"plan_id": "invalid"}}');
  END IF;
  IF EXISTS (SELECT 1 FROM ccm.change_requests WHERE org_id = _org AND kind = _kind AND status = 'pending') THEN
    PERFORM ccm.fail('request_exists');
  END IF;
  INSERT INTO ccm.change_requests(org_id, kind, payload, requested_by) VALUES (_org, _kind, coalesce(_payload, '{}'), _actor)
  RETURNING request_id INTO id;
  RETURN id;
END $f$;

CREATE OR REPLACE FUNCTION ccm.change_request_cancel(_org text, _actor uuid, _id uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE ar text := ccm.actor_role(_org, _actor); r ccm.change_requests;
BEGIN
  IF NOT ccm.org_guard(_org) OR ar IS NULL OR ar NOT IN ('owner','admin') THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO r FROM ccm.change_requests WHERE org_id = _org AND request_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF r.kind = 'org_deletion' AND ar <> 'owner' THEN PERFORM ccm.fail('forbidden'); END IF;
  IF r.status <> 'pending' THEN PERFORM ccm.fail('request_closed'); END IF;
  UPDATE ccm.change_requests SET status = 'cancelled', decided_by = 'requester', decided_at = now() WHERE request_id = _id;
END $f$;

-- Nur Betreiber (deploy/ops/change-requests.sh), nicht für ccm_app/ccm_worker freigegeben.
-- org_deletion: Organisation beenden (status ended, Versand gesperrt, Sitzungen und Einladungen beendet).
-- Das endgültige Löschen der Daten ist ein eigener, dokumentierter Betreiberschritt nach Ablauf der Aufbewahrungsfrist.
CREATE OR REPLACE FUNCTION ccm.change_request_apply(_id uuid, _operator text, _note text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r ccm.change_requests; n int := 0;
BEGIN
  IF coalesce(btrim(_operator), '') = '' THEN PERFORM ccm.fail('invalid', '{"fields": {"operator": "required"}}'); END IF;
  SELECT * INTO r FROM ccm.change_requests WHERE request_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF r.status <> 'pending' THEN PERFORM ccm.fail('request_closed'); END IF;
  IF r.kind = 'sender_change' THEN
    UPDATE ccm.sender_identities
       SET from_name = coalesce(nullif(btrim(r.payload->>'from_name'), ''), from_name),
           reply_to = CASE WHEN r.payload ? 'reply_to' THEN nullif(lower(btrim(r.payload->>'reply_to')), '') ELSE reply_to END
     WHERE org_id = r.org_id AND is_default;
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n = 0 THEN PERFORM ccm.fail('not_found', '{"reason": "no_default_sender"}'); END IF;
  ELSIF r.kind = 'plan_change' THEN
    UPDATE ccm.orgs SET plan_id = r.payload->>'plan_id' WHERE org_id = r.org_id;
  ELSIF r.kind = 'org_deletion' THEN
    UPDATE ccm.orgs SET status = 'ended', sending_mode = 'locked', marketing_enabled = false WHERE org_id = r.org_id;
    DELETE FROM ccm.sessions WHERE org_id = r.org_id;
    UPDATE ccm.invitations SET status = 'revoked', revoked_at = now() WHERE org_id = r.org_id AND status = 'pending';
  END IF;
  UPDATE ccm.change_requests SET status = 'applied', decided_by = _operator, decided_at = now(), decision_note = left(_note, 500)
   WHERE request_id = _id;
  PERFORM ccm.log(r.org_id, NULL, 'operator', 'change_request.applied', 'change_request', _id::text,
                  jsonb_build_object('kind', r.kind, 'by', _operator), NULL);
  RETURN jsonb_build_object('request_id', _id, 'kind', r.kind, 'org_id', r.org_id, 'status', 'applied');
END $f$;

CREATE OR REPLACE FUNCTION ccm.change_request_reject(_id uuid, _operator text, _note text)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE r ccm.change_requests;
BEGIN
  IF coalesce(btrim(_operator), '') = '' THEN PERFORM ccm.fail('invalid', '{"fields": {"operator": "required"}}'); END IF;
  SELECT * INTO r FROM ccm.change_requests WHERE request_id = _id FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  IF r.status <> 'pending' THEN PERFORM ccm.fail('request_closed'); END IF;
  UPDATE ccm.change_requests SET status = 'rejected', decided_by = _operator, decided_at = now(), decision_note = left(_note, 500)
   WHERE request_id = _id;
  PERFORM ccm.log(r.org_id, NULL, 'operator', 'change_request.rejected', 'change_request', _id::text,
                  jsonb_build_object('kind', r.kind, 'by', _operator), NULL);
  RETURN jsonb_build_object('request_id', _id, 'kind', r.kind, 'org_id', r.org_id, 'status', 'rejected');
END $f$;

-- =====================================================================================================
-- Abrechnung: Monatsabschluss (Worker), Export und Bestätigung (Betreiber)
-- =====================================================================================================
-- Für jeden abgeschlossenen Monat der letzten _months Monate (UTC) je Organisation ein Ereignis 'emails_sent'
-- (Summe usage_ledger.kind = 'email_sent'). Idempotent über idempotency_key. -> Zahl neu angelegter Ereignisse
CREATE OR REPLACE FUNCTION ccm.billing_close_months(_months int DEFAULT 3)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int; cur_month timestamp := date_trunc('month', now() AT TIME ZONE 'UTC');
BEGIN
  WITH p AS (
    SELECT g::date AS period
      FROM generate_series(cur_month - make_interval(months => greatest(least(_months, 24), 1)), cur_month - interval '1 month',
                           interval '1 month') g),
  agg AS (
    SELECT l.org_id, p.period, sum(l.quantity)::bigint AS q
      FROM p JOIN ccm.usage_ledger l
        ON l.kind = 'email_sent' AND l.at >= (p.period::timestamp AT TIME ZONE 'UTC')
       AND l.at < ((p.period + interval '1 month') AT TIME ZONE 'UTC')
     GROUP BY l.org_id, p.period
    HAVING sum(l.quantity) > 0)
  INSERT INTO ccm.billing_events(org_id, period, kind, quantity, plan_id, price_ref, billing_ref, idempotency_key)
  SELECT a.org_id, a.period, 'emails_sent', a.q, o.plan_id, pl.price_ref, o.billing_ref,
         a.org_id || ':' || to_char(a.period, 'YYYY-MM') || ':emails_sent'
    FROM agg a JOIN ccm.orgs o ON o.org_id = a.org_id JOIN ccm.plans pl ON pl.plan_id = o.plan_id
  ON CONFLICT (idempotency_key) DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $f$;

-- Offene Ereignisse als JSON; mit _mark werden sie 'exported'. Nur Betreiber.
CREATE OR REPLACE FUNCTION ccm.billing_export(_limit int, _mark boolean)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE out jsonb; e record;
BEGIN
  SELECT coalesce(jsonb_agg(jsonb_build_object('event_id', b.event_id, 'idempotency_key', b.idempotency_key, 'org_id', b.org_id,
                                               'billing_ref', b.billing_ref, 'period', to_char(b.period, 'YYYY-MM'), 'kind', b.kind,
                                               'quantity', b.quantity, 'plan_id', b.plan_id, 'price_ref', b.price_ref,
                                               'created_at', b.created_at) ORDER BY b.created_at), '[]'::jsonb)
    INTO out
    FROM (SELECT * FROM ccm.billing_events WHERE status = 'pending' ORDER BY created_at LIMIT greatest(_limit, 1)
          FOR UPDATE SKIP LOCKED) b;
  IF _mark THEN
    FOR e IN SELECT x->>'event_id' AS id, x->>'org_id' AS org FROM jsonb_array_elements(out) x LOOP
      UPDATE ccm.billing_events SET status = 'exported', exported_at = now() WHERE event_id = e.id::uuid;
      PERFORM ccm.log(e.org, NULL, 'operator', 'billing.exported', 'billing_event', e.id, '{}'::jsonb, NULL);
    END LOOP;
  END IF;
  RETURN out;
END $f$;

-- RyhPay hat übernommen ('acked') bzw. Export zurücksetzen ('pending'). Nur Betreiber.
CREATE OR REPLACE FUNCTION ccm.billing_set_status(_key text, _status text)
RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE n int; b ccm.billing_events;
BEGIN
  IF _status NOT IN ('acked','pending') THEN PERFORM ccm.fail('invalid'); END IF;
  UPDATE ccm.billing_events SET status = _status,
         acked_at = CASE WHEN _status = 'acked' THEN now() END,
         exported_at = CASE WHEN _status = 'pending' THEN NULL ELSE exported_at END
   WHERE idempotency_key = _key AND status = 'exported' RETURNING * INTO b;
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n > 0 THEN
    PERFORM ccm.log(b.org_id, NULL, 'operator', 'billing.' || _status, 'billing_event', b.event_id::text, '{}'::jsonb, NULL);
  END IF;
  RETURN n;
END $f$;

-- Aufräumen: abgelaufene Einladungen markieren, ausstehende Identitäten löschen. -> Zahl geänderter Zeilen
CREATE OR REPLACE FUNCTION ccm.org_housekeeping() RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE a int; b int;
BEGIN
  UPDATE ccm.invitations SET status = 'expired' WHERE status = 'pending' AND expires_at <= now();
  GET DIAGNOSTICS a = ROW_COUNT;
  DELETE FROM ccm.pending_identities WHERE expires_at <= now();
  GET DIAGNOSTICS b = ROW_COUNT;
  RETURN a + b;
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen (neue Funktionen sind sonst für PUBLIC ausführbar)
-- =====================================================================================================
REVOKE ALL ON FUNCTION
  ccm.quota_check(text, text, int), ccm.invite_reject_reason(ccm.invitations, text, boolean, text),
  ccm.invite_bind(bytea, text, text, text, boolean, text, text, inet),
  ccm.login_begin_v2(bytea, text, text, text, bytea), ccm.login_take_v2(bytea),
  ccm.login_complete_v2(text, text, text, boolean, text, text, bytea, bytea, bytea, interval, inet),
  ccm.invite_accept_pending(bytea, bytea, bytea, interval, inet), ccm.invite_info(bytea), ccm.actor_role(text, uuid),
  ccm.invite_create(text, uuid, text, text, bytea), ccm.invite_renew(text, uuid, uuid, bytea), ccm.invite_revoke(text, uuid, uuid),
  ccm.member_guard(text, uuid, uuid, text, text, boolean), ccm.member_change(text, uuid, uuid, text, text),
  ccm.member_remove(text, uuid, uuid), ccm.member_revoke_sessions(text, uuid, uuid),
  ccm.session_public_id(bytea), ccm.my_sessions(bytea), ccm.my_sessions_revoke(bytea, text),
  ccm.change_request_create(text, uuid, text, jsonb), ccm.change_request_cancel(text, uuid, uuid),
  ccm.change_request_apply(uuid, text, text), ccm.change_request_reject(uuid, text, text),
  ccm.billing_close_months(int), ccm.billing_export(int, boolean), ccm.billing_set_status(text, text), ccm.org_housekeeping()
FROM PUBLIC;
GRANT EXECUTE ON FUNCTION
  ccm.quota_check(text, text, int),
  ccm.login_begin_v2(bytea, text, text, text, bytea), ccm.login_take_v2(bytea),
  ccm.login_complete_v2(text, text, text, boolean, text, text, bytea, bytea, bytea, interval, inet),
  ccm.invite_accept_pending(bytea, bytea, bytea, interval, inet), ccm.invite_info(bytea),
  ccm.invite_create(text, uuid, text, text, bytea), ccm.invite_renew(text, uuid, uuid, bytea), ccm.invite_revoke(text, uuid, uuid),
  ccm.member_change(text, uuid, uuid, text, text), ccm.member_remove(text, uuid, uuid), ccm.member_revoke_sessions(text, uuid, uuid),
  ccm.my_sessions(bytea), ccm.my_sessions_revoke(bytea, text),
  ccm.change_request_create(text, uuid, text, jsonb), ccm.change_request_cancel(text, uuid, uuid)
TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.quota_check(text, text, int), ccm.billing_close_months(int), ccm.org_housekeeping() TO ccm_worker;
RESET ROLE;
