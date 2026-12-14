-- Strang Kontakte und Einwilligung: Rechte, Double-Opt-in (Token nur als Hash), Systemmails (Warteschlange), Abmeldung,
-- Sperrliste, Betroffenenrechte (Auskunft/Vergessen), Zielgruppe für Marketing (Schnittstelle für den Strang Kampagnen).
--
-- Einwilligungsstatus je (Kontakt, Zweck) = jüngste Zeile in ccm.consents (ORDER BY at DESC, consent_id DESC).
-- Funktionen dieses Strangs schreiben `at` mit clock_timestamp(), damit mehrere Zeilen einer Transaktion eindeutig geordnet sind.
-- Rechtlicher Rahmen (Entwurf, juristische Prüfung steht aus): DSGVO-artige Einwilligung, Vietnam Dekret 13/2023/NĐ-CP
-- (ausdrückliche Einwilligung, Widerruf, Auskunft/Löschung) und Dekret 91/2020/NĐ-CP (Werbe-Mails nur mit vorheriger Einwilligung,
-- Absenderangabe, Abmeldung binnen 24 h wirksam – hier sofort).
SET search_path = '';
SET ROLE ccm_owner;

-- ---------- Rechte ----------
INSERT INTO ccm.role_permissions(role, permission)
SELECT r, p FROM (VALUES ('owner'), ('admin')) v(r), unnest(ARRAY['contacts.export','contacts.consent','suppressions.manage']) p
ON CONFLICT DO NOTHING;

-- ---------- Double-Opt-in: einmal nutzbare Bestätigungs-Token (nur SHA-256), 7 Tage gültig ----------
-- Das Token selbst wird nirgends gespeichert: token = HMAC(CCM_UNSUB_KEY, 'doi:v1:' || mail_id) (ccm/w_contacts.py),
-- API (Hash ablegen) und Worker (Link in die Mail) leiten es unabhängig ab.
CREATE TABLE IF NOT EXISTS ccm.consent_tokens (
  token_hash bytea PRIMARY KEY,
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  contact_id uuid NOT NULL REFERENCES ccm.contacts(contact_id) ON DELETE CASCADE,
  request_consent_id uuid REFERENCES ccm.consents(consent_id) ON DELETE SET NULL,   -- die Zeile 'pending'
  mail_id uuid NOT NULL,
  purpose text NOT NULL DEFAULT 'marketing' CHECK (purpose IN ('marketing')),
  text_version text NOT NULL CHECK (length(btrim(text_version)) BETWEEN 1 AND 100),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days',
  used_at timestamptz);
CREATE INDEX IF NOT EXISTS consent_tokens_contact ON ccm.consent_tokens(contact_id, created_at DESC);

-- ---------- Systemmails (Warteschlange; kein Teil von messages/send_jobs, keine Nutzerinhalte) ----------
CREATE TABLE IF NOT EXISTS ccm.system_mails (
  mail_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id text NOT NULL REFERENCES ccm.orgs(org_id),
  to_email text NOT NULL CHECK (length(to_email) <= 254),
  kind text NOT NULL CHECK (kind IN ('doi_confirm')),
  locale text NOT NULL DEFAULT 'en' CHECK (locale IN ('en','de','vi')),
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,     -- doi_confirm: {contact_id, consent_id, text_version}; nie ein Token
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sending','sent','failed','blocked')),
  attempts int NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  locked_until timestamptz,
  first_attempt_at timestamptz,
  provider_email_id text,
  last_error text CHECK (length(last_error) <= 300),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz);
CREATE INDEX IF NOT EXISTS system_mails_due ON ccm.system_mails(next_attempt_at) WHERE status IN ('queued','sending');
CREATE INDEX IF NOT EXISTS system_mails_org ON ccm.system_mails(org_id, created_at DESC);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['consent_tokens','system_mails'] LOOP
    EXECUTE format('ALTER TABLE ccm.%I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE ccm.%I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant ON ccm.%I', t);
    EXECUTE format('CREATE POLICY tenant ON ccm.%I USING (org_id = ccm.current_org()) WITH CHECK (org_id = ccm.current_org())', t);
    EXECUTE format('DROP POLICY IF EXISTS system ON ccm.%I', t);
    EXECUTE format('CREATE POLICY system ON ccm.%I TO ccm_owner USING (true) WITH CHECK (true)', t);
  END LOOP;
END $$;

-- Zusätzliche (einschränkende) Regeln für die API-Rolle:
-- Einwilligungen: 'granted' nur mit Nachweis (imported_evidence/form) – 'double_opt_in' + 'granted' entsteht ausschließlich in
-- ccm.doi_confirm; nur für Kontakte des eigenen Mandanten (Unterabfrage unter RLS).
DROP POLICY IF EXISTS app_insert_rules ON ccm.consents;
CREATE POLICY app_insert_rules ON ccm.consents AS RESTRICTIVE FOR INSERT TO ccm_app
  WITH CHECK (((status = 'granted' AND method IN ('imported_evidence','form'))
                OR (status = 'pending' AND method = 'double_opt_in')
                OR (status = 'withdrawn' AND method = 'manual_withdrawal'))
              AND EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.contact_id = consents.contact_id));
DROP POLICY IF EXISTS app_insert_rules ON ccm.consent_tokens;
CREATE POLICY app_insert_rules ON ccm.consent_tokens AS RESTRICTIVE FOR INSERT TO ccm_app
  WITH CHECK (used_at IS NULL AND EXISTS (SELECT 1 FROM ccm.contacts c WHERE c.contact_id = consent_tokens.contact_id));
-- Sperrliste: Beschwerden und harte Bounces kann die API nie entfernen.
DROP POLICY IF EXISTS app_delete_rules ON ccm.suppressions;
CREATE POLICY app_delete_rules ON ccm.suppressions AS RESTRICTIVE FOR DELETE TO ccm_app
  USING (reason IN ('manual','unsubscribed'));

GRANT SELECT, INSERT ON ccm.consent_tokens, ccm.system_mails TO ccm_app;
GRANT INSERT ON ccm.consents TO ccm_app;
GRANT INSERT, DELETE ON ccm.suppressions TO ccm_app;
GRANT SELECT ON ccm.consent_tokens, ccm.system_mails TO ccm_worker;

-- =====================================================================================================
-- Einwilligung und Zielgruppe (Schnittstelle für Strang Kampagnen)
-- =====================================================================================================
-- Jüngste Einwilligung je Kontakt und Zweck ('none', wenn es keine gibt).
CREATE OR REPLACE FUNCTION ccm.consent_status(_org text, _contact uuid, _purpose text DEFAULT 'marketing') RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((SELECT k.status FROM ccm.consents k
                    WHERE ccm.org_guard(_org) AND k.org_id = _org AND k.contact_id = _contact AND k.purpose = _purpose
                    ORDER BY k.at DESC, k.consent_id DESC LIMIT 1), 'none') $f$;

-- ccm.marketing_allowed(_org text, _contact uuid) RETURNS boolean
-- true genau dann, wenn der Kontakt zum Mandanten gehört, die jüngste Einwilligung (purpose 'marketing') 'granted' ist
-- und für den Hash der Adresse keine Sperre mit scope 'all' oder 'marketing' besteht.
CREATE OR REPLACE FUNCTION ccm.marketing_allowed(_org text, _contact uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT coalesce((
    SELECT ccm.consent_status(_org, c.contact_id, 'marketing') = 'granted'
           AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                            WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
      FROM ccm.contacts c WHERE ccm.org_guard(_org) AND c.org_id = _org AND c.contact_id = _contact), false) $f$;

-- ccm.marketing_audience(_org text, _group_ids uuid[], _tags text[])
--   RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
-- Empfänger für Marketing/Newsletter (Strang Kampagnen):
--   - Auswahl: Mitglied einer der Gruppen ODER mindestens einer der Tags. Sind beide leer/NULL: alle Kontakte des Mandanten.
--   - nur mit jüngster Einwilligung 'granted' (purpose 'marketing'),
--   - nie gesperrte Adressen (scope 'all' oder 'marketing', Hash sha256(org || ':' || email_norm)),
--   - je email_norm höchstens eine Zeile (die älteste Kontaktzeile), sortiert nach email_norm.
-- org_guard: für ccm_app nur der Mandant der Transaktion; ccm_worker darf jeden Mandanten abfragen.
-- orgs.marketing_enabled prüft diese Funktion NICHT – das bleibt Aufgabe des Versands (Strang Kampagnen).
CREATE OR REPLACE FUNCTION ccm.marketing_audience(_org text, _group_ids uuid[], _tags text[])
RETURNS TABLE(contact_id uuid, email text, email_norm text, first_name text, last_name text, salutation text, locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email, c.email_norm, c.first_name, c.last_name, c.salutation, c.locale
    FROM ccm.contacts c
   WHERE ccm.org_guard(_org) AND c.org_id = _org
     AND ((coalesce(cardinality(_group_ids), 0) = 0 AND coalesce(cardinality(_tags), 0) = 0)
          OR EXISTS (SELECT 1 FROM ccm.contact_group_members gm
                      WHERE gm.org_id = _org AND gm.contact_id = c.contact_id AND gm.group_id = ANY (_group_ids))
          OR c.tags && coalesce(_tags, '{}'::text[]))
     AND (SELECT k.status FROM ccm.consents k
           WHERE k.org_id = _org AND k.contact_id = c.contact_id AND k.purpose = 'marketing'
           ORDER BY k.at DESC, k.consent_id DESC LIMIT 1) = 'granted'
     AND NOT EXISTS (SELECT 1 FROM ccm.suppressions s
                      WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, c.email_norm) AND s.scope IN ('all','marketing'))
   ORDER BY c.email_norm, c.created_at, c.contact_id $f$;

-- =====================================================================================================
-- Abmeldung (öffentlich, /u/...). Der Aufrufer hat das HMAC-Token (ccm.unsub.verify) bereits geprüft.
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.public_org(_org text)
RETURNS TABLE(org_id text, display_name text, primary_color text, has_logo boolean, legal_name text, legal_address text,
              default_locale text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT o.org_id, o.display_name, o.primary_color, o.logo_png IS NOT NULL, o.legal_name, o.legal_address, o.default_locale
    FROM ccm.orgs o WHERE o.org_id = _org AND o.status <> 'ended' $f$;

CREATE OR REPLACE FUNCTION ccm.unsub_state(_org text, _email_norm text, _scope text)
RETURNS TABLE(contact_locale text, suppressed boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT (SELECT c.locale FROM ccm.contacts c WHERE c.org_id = _org AND c.email_norm = _email_norm),
         EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.org_id = _org AND s.email_hash = ccm.email_hash(_org, _email_norm)
                    AND (s.scope = _scope OR s.scope = 'all')) $f$;

-- Sperre (reason 'unsubscribed', scope wie im Link) + Widerruf der Einwilligung, falls ein Kontakt existiert. Idempotent.
-- Protokoll ohne Adresse.
CREATE OR REPLACE FUNCTION ccm.unsubscribe_apply(_org text, _email_norm text, _scope text, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE cid uuid; st text; n int; changed boolean := false;
BEGIN
  IF _scope NOT IN ('all','marketing') OR NOT EXISTS (SELECT 1 FROM ccm.orgs WHERE org_id = _org AND status <> 'ended')
     OR _email_norm IS NULL OR _email_norm <> lower(btrim(_email_norm)) THEN
    PERFORM ccm.fail('not_found');
  END IF;
  INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
  VALUES (_org, ccm.email_hash(_org, _email_norm), 'unsubscribed', _scope, 'unsubscribe_link') ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  changed := n > 0;
  SELECT c.contact_id INTO cid FROM ccm.contacts c WHERE c.org_id = _org AND c.email_norm = _email_norm;
  IF cid IS NOT NULL THEN
    SELECT k.status INTO st FROM ccm.consents k WHERE k.org_id = _org AND k.contact_id = cid AND k.purpose = 'marketing'
     ORDER BY k.at DESC, k.consent_id DESC LIMIT 1;
    IF st IN ('granted','pending') THEN
      INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, ip_prefix, evidence)
      VALUES (_org, cid, 'marketing', 'withdrawn', clock_timestamp(), 'unsubscribe', _ip,
              jsonb_build_object('via', 'unsubscribe_link', 'scope', _scope));
      changed := true;
    END IF;
  END IF;
  IF changed THEN
    PERFORM ccm.log(_org, NULL, 'recipient', 'contact.unsubscribed', 'contact', cid::text,
                    jsonb_build_object('scope', _scope, 'contact_known', cid IS NOT NULL), _ip);
  END IF;
  RETURN jsonb_build_object('changed', changed, 'contact_known', cid IS NOT NULL);
END $f$;

-- =====================================================================================================
-- Double-Opt-in bestätigen (öffentlich, /c/...). Zugang nur über das Token (Hash).
-- =====================================================================================================
CREATE OR REPLACE FUNCTION ccm.doi_state(_org text, _token_hash bytea)
RETURNS TABLE(state text, contact_locale text, text_version text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT CASE WHEN t.used_at IS NOT NULL THEN 'used' WHEN t.expires_at < now() THEN 'expired' ELSE 'valid' END,
         c.locale, t.text_version
    FROM ccm.consent_tokens t JOIN ccm.contacts c ON c.contact_id = t.contact_id
   WHERE t.org_id = _org AND t.token_hash = _token_hash $f$;

-- -> 'confirmed' | 'used' | 'expired' | NULL (unbekannt)
CREATE OR REPLACE FUNCTION ccm.doi_confirm(_org text, _token_hash bytea, _ip inet) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE t ccm.consent_tokens; cid uuid;
BEGIN
  SELECT * INTO t FROM ccm.consent_tokens WHERE org_id = _org AND token_hash = _token_hash FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF t.used_at IS NOT NULL THEN RETURN 'used'; END IF;
  IF t.expires_at < now() THEN RETURN 'expired'; END IF;
  UPDATE ccm.consent_tokens SET used_at = now() WHERE token_hash = _token_hash;
  INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, ip_prefix, evidence)
  VALUES (_org, t.contact_id, t.purpose, 'granted', clock_timestamp(), 'double_opt_in', t.text_version, _ip,
          jsonb_build_object('request_consent_id', t.request_consent_id, 'mail_id', t.mail_id, 'requested_at', t.created_at,
                             'requested_by', t.created_by, 'via', 'confirmation_page'))
  RETURNING consent_id INTO cid;
  PERFORM ccm.log(_org, NULL, 'recipient', 'consent.doi_confirmed', 'contact', t.contact_id::text,
                  jsonb_build_object('consent_id', cid, 'text_version', t.text_version), _ip);
  RETURN 'confirmed';
END $f$;

-- =====================================================================================================
-- Systemmails im Worker
-- =====================================================================================================
-- Vergabe wie claim_jobs: fällige Mails, abgelaufene Leases innerhalb von 23 h (Idempotency-Fenster bei Resend), sonst 'failed'.
-- Pausierte/beendete Mandanten: bleiben in der Warteschlange.
CREATE OR REPLACE FUNCTION ccm.claim_system_mails(_limit int, _lease interval)
RETURNS TABLE(mail_id uuid, org_id text, kind text, attempts int)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  UPDATE ccm.system_mails s SET status = 'failed', locked_until = NULL, last_error = 'lease_expired_after_idempotency_window'
   WHERE s.status = 'sending' AND s.locked_until < now() AND s.first_attempt_at < now() - interval '23 hours';
  RETURN QUERY
  WITH cand AS (
    SELECT s.mail_id FROM ccm.system_mails s
      JOIN ccm.orgs o ON o.org_id = s.org_id
      JOIN ccm.org_limits l ON l.org_id = s.org_id
     WHERE ((s.status = 'queued' AND s.next_attempt_at <= now()) OR (s.status = 'sending' AND s.locked_until < now()))
       AND o.status IN ('active','onboarding') AND l.paused_reason IS NULL
     ORDER BY s.next_attempt_at
     LIMIT _limit
     FOR UPDATE OF s SKIP LOCKED)
  UPDATE ccm.system_mails s SET status = 'sending', locked_until = now() + _lease, attempts = s.attempts + 1,
         first_attempt_at = coalesce(s.first_attempt_at, now())
    FROM cand WHERE s.mail_id = cand.mail_id
  RETURNING s.mail_id, s.org_id, s.kind, s.attempts;
END $f$;

-- _outcome: 'sent' | 'retry' | 'failed' | 'blocked'. Versandte Systemmails zählen im Verbrauch (reserviert + versendet).
CREATE OR REPLACE FUNCTION ccm.system_mail_result(_mail uuid, _outcome text, _provider_id text, _error text, _retry_at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE s ccm.system_mails;
BEGIN
  SELECT * INTO s FROM ccm.system_mails WHERE mail_id = _mail FOR UPDATE;
  IF NOT FOUND OR s.status <> 'sending' THEN RETURN; END IF;
  IF _outcome = 'sent' THEN
    UPDATE ccm.system_mails SET status = 'sent', provider_email_id = left(_provider_id, 100), sent_at = now(), locked_until = NULL,
           last_error = NULL WHERE mail_id = _mail;
    INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (s.org_id, 'email_reserved', 1, _mail), (s.org_id, 'email_sent', 1, _mail)
    ON CONFLICT DO NOTHING;
  ELSIF _outcome = 'retry' AND s.first_attempt_at > now() - interval '23 hours' AND s.attempts < 6 THEN
    UPDATE ccm.system_mails SET status = 'queued', next_attempt_at = coalesce(_retry_at, now() + interval '5 minutes'),
           locked_until = NULL, last_error = left(_error, 300) WHERE mail_id = _mail;
  ELSE
    UPDATE ccm.system_mails SET status = CASE WHEN _outcome = 'blocked' THEN 'blocked' ELSE 'failed' END, locked_until = NULL,
           last_error = left(_error, 300) WHERE mail_id = _mail;
    -- Nicht versandte Bestätigungsanfrage: Token sofort ungültig
    UPDATE ccm.consent_tokens SET expires_at = least(expires_at, now()) WHERE mail_id = _mail AND used_at IS NULL;
  END IF;
END $f$;

-- Aufräumen: abgelaufene/benutzte Token nach 90 Tagen, abgeschlossene Systemmails nach 180 Tagen
-- (der Nachweis steht in ccm.consents.evidence).
CREATE OR REPLACE FUNCTION ccm.contacts_cleanup() RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = '' AS $f$
  DELETE FROM ccm.consent_tokens WHERE coalesce(used_at, expires_at) < now() - interval '90 days';
  DELETE FROM ccm.system_mails WHERE status IN ('sent','failed','blocked') AND created_at < now() - interval '180 days' $f$;

-- =====================================================================================================
-- Betroffenenrechte: Kontakt vergessen
-- =====================================================================================================
-- Löscht den Kontakt (Einwilligungen, Gruppen, Token per CASCADE) und ersetzt die Adresse in Versand- und Eingangsdaten
-- des Mandanten durch 'deleted@invalid' bzw. ein Pseudonym 'deleted-<16 hex des Sperr-Hashs>@invalid' (eindeutig je Adresse,
-- damit Primärschlüssel je Nachricht bestehen bleiben). Die Sperrliste (nur Hash) bleibt erhalten.
-- Inhalte (Betreff/Text von Nachrichten) werden nicht verändert.
CREATE OR REPLACE FUNCTION ccm.forget_contact(_org text, _contact uuid, _user uuid, _ip inet) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
DECLARE k ccm.contacts; addr text[]; res jsonb; n_mr int; n_sj int; n_ev int; n_in int; n_msg int; n_conv int; n_sys int;
BEGIN
  IF NOT ccm.org_guard(_org) THEN PERFORM ccm.fail('forbidden'); END IF;
  SELECT * INTO k FROM ccm.contacts WHERE org_id = _org AND contact_id = _contact FOR UPDATE;
  IF NOT FOUND THEN PERFORM ccm.fail('not_found'); END IF;
  -- alle Adressen dieses Kontakts in Versanddaten (auch frühere, über contact_id)
  addr := ARRAY(SELECT DISTINCT x FROM (
            SELECT k.email_norm AS x
            UNION SELECT mr.email_norm FROM ccm.message_recipients mr WHERE mr.org_id = _org AND mr.contact_id = _contact) a);
  DELETE FROM ccm.contacts WHERE contact_id = _contact;

  UPDATE ccm.message_recipients mr
     SET email = 'deleted@invalid', name = NULL, contact_id = NULL,
         email_norm = 'deleted-' || left(encode(ccm.email_hash(_org, mr.email_norm), 'hex'), 16) || '@invalid'
   WHERE mr.org_id = _org AND (mr.email_norm = ANY (addr) OR mr.contact_id = _contact);
  GET DIAGNOSTICS n_mr = ROW_COUNT;
  UPDATE ccm.send_jobs j
     SET contact_id = NULL,
         recipient_norm = CASE WHEN j.recipient_norm IS NULL THEN NULL
                               ELSE 'deleted-' || left(encode(ccm.email_hash(_org, j.recipient_norm), 'hex'), 16) || '@invalid' END
   WHERE j.org_id = _org AND (j.recipient_norm = ANY (addr) OR j.contact_id = _contact);
  GET DIAGNOSTICS n_sj = ROW_COUNT;
  UPDATE ccm.delivery_events e
     SET recipients = ARRAY(SELECT CASE WHEN r = ANY (addr) THEN 'deleted@invalid' ELSE r END FROM unnest(e.recipients) r)
   WHERE e.org_id = _org AND e.recipients && addr;
  GET DIAGNOSTICS n_ev = ROW_COUNT;
  -- Adresslisten (jsonb [{email, name}]) in Entwürfen/Nachrichten und Eingängen
  UPDATE ccm.messages m SET
     to_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.to_addrs) a),
     cc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.cc_addrs) a),
     bcc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid') ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(m.bcc_addrs) a),
     recipient_contact_ids = array_remove(m.recipient_contact_ids, _contact)
   WHERE m.org_id = _org AND (_contact = ANY (m.recipient_contact_ids)
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(m.to_addrs || m.cc_addrs || m.bcc_addrs) a WHERE lower(btrim(a->>'email')) = ANY (addr)));
  GET DIAGNOSTICS n_msg = ROW_COUNT;
  UPDATE ccm.inbound_messages i SET
     from_email = CASE WHEN lower(i.from_email) = ANY (addr) THEN 'deleted@invalid' ELSE i.from_email END,
     from_name = CASE WHEN lower(i.from_email) = ANY (addr) THEN NULL ELSE i.from_name END,
     to_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid', 'name', NULL) ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(i.to_addrs) a),
     cc_addrs = (SELECT coalesce(jsonb_agg(CASE WHEN lower(btrim(a->>'email')) = ANY (addr)
                   THEN jsonb_build_object('email', 'deleted@invalid', 'name', NULL) ELSE a END), '[]'::jsonb) FROM jsonb_array_elements(i.cc_addrs) a)
   WHERE i.org_id = _org AND (lower(i.from_email) = ANY (addr)
     OR EXISTS (SELECT 1 FROM jsonb_array_elements(i.to_addrs || i.cc_addrs) a WHERE lower(btrim(a->>'email')) = ANY (addr)));
  GET DIAGNOSTICS n_in = ROW_COUNT;
  UPDATE ccm.conversations c SET
     participants = ARRAY(SELECT CASE WHEN p = ANY (addr) THEN 'deleted@invalid' ELSE p END FROM unnest(c.participants) p),
     last_from = CASE WHEN lower(c.last_from) = ANY (addr) THEN 'deleted@invalid' ELSE c.last_from END
   WHERE c.org_id = _org AND (c.participants && addr OR lower(c.last_from) = ANY (addr));
  GET DIAGNOSTICS n_conv = ROW_COUNT;
  UPDATE ccm.system_mails s SET to_email = 'deleted@invalid',
         status = CASE WHEN s.status IN ('queued','sending') THEN 'blocked' ELSE s.status END,
         last_error = CASE WHEN s.status IN ('queued','sending') THEN 'contact_forgotten' ELSE s.last_error END
   WHERE s.org_id = _org AND lower(s.to_email) = ANY (addr);
  GET DIAGNOSTICS n_sys = ROW_COUNT;

  res := jsonb_build_object('message_recipients', n_mr, 'send_jobs', n_sj, 'delivery_events', n_ev, 'messages', n_msg,
                            'inbound_messages', n_in, 'conversations', n_conv, 'system_mails', n_sys);
  PERFORM ccm.log(_org, _user, NULL, 'contact.forgotten', 'contact', _contact::text, res, _ip);
  RETURN res;
END $f$;

-- =====================================================================================================
-- Rechte auf Funktionen
-- =====================================================================================================
REVOKE ALL ON FUNCTION ccm.consent_status(text, uuid, text), ccm.marketing_allowed(text, uuid),
  ccm.marketing_audience(text, uuid[], text[]), ccm.public_org(text), ccm.unsub_state(text, text, text),
  ccm.unsubscribe_apply(text, text, text, inet), ccm.doi_state(text, bytea), ccm.doi_confirm(text, bytea, inet),
  ccm.claim_system_mails(int, interval), ccm.system_mail_result(uuid, text, text, text, timestamptz), ccm.contacts_cleanup(),
  ccm.forget_contact(text, uuid, uuid, inet) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.consent_status(text, uuid, text), ccm.marketing_allowed(text, uuid),
  ccm.marketing_audience(text, uuid[], text[]) TO ccm_app, ccm_worker;
GRANT EXECUTE ON FUNCTION ccm.public_org(text), ccm.unsub_state(text, text, text), ccm.unsubscribe_apply(text, text, text, inet),
  ccm.doi_state(text, bytea), ccm.doi_confirm(text, bytea, inet), ccm.forget_contact(text, uuid, uuid, inet) TO ccm_app;
GRANT EXECUTE ON FUNCTION ccm.claim_system_mails(int, interval), ccm.system_mail_result(uuid, text, text, text, timestamptz),
  ccm.contacts_cleanup() TO ccm_worker;
RESET ROLE;
