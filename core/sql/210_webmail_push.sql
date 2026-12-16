SET ROLE ccm_owner;
-- 210: Browser-Push bei neuer Post (ab 2.13.0). Der Worker liest vor dem Zustandsabgleich den INBOX-Stand, ermittelt danach die
-- Empfänger (Eigentümer des persönlichen Postfachs oder Mitglieder mit Leserecht, aktive Mitgliedschaft) und meldet das Ergebnis.
-- Keine Inhalte: nur Postfach-ID und Anzahl.
CREATE OR REPLACE FUNCTION ccm.webmail_inbox_state(_mailbox uuid) RETURNS TABLE(uidvalidity bigint, uidnext bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT s.uidvalidity, s.uidnext FROM ccm.webmail_state s WHERE s.mailbox_id = _mailbox AND upper(s.folder) = 'INBOX' LIMIT 1 $f$;

CREATE OR REPLACE FUNCTION ccm.webmail_push_targets(_mailbox uuid)
RETURNS TABLE(subscription_id uuid, endpoint text, p256dh text, auth text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT p.subscription_id, p.endpoint, p.p256dh, p.auth
    FROM ccm.mailboxes m
    JOIN ccm.webmail_push_subscriptions p ON p.org_id = m.org_id
    JOIN ccm.memberships ms ON ms.org_id = m.org_id AND ms.user_id = p.user_id AND ms.status = 'active'
   WHERE m.mailbox_id = _mailbox AND m.status = 'active' AND ccm.org_guard(m.org_id)
     AND ((m.kind = 'personal' AND m.owner_user_id = p.user_id)
          OR EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = m.mailbox_id AND mm.user_id = p.user_id AND mm.can_read))
   LIMIT 50 $f$;

CREATE OR REPLACE FUNCTION ccm.webmail_push_result(_sub uuid, _result text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $f$
BEGIN
  IF _result = 'ok' THEN
    UPDATE ccm.webmail_push_subscriptions SET last_used_at = now() WHERE subscription_id = _sub;
  ELSIF _result = 'gone' THEN
    DELETE FROM ccm.webmail_push_subscriptions WHERE subscription_id = _sub;
  END IF;
END $f$;

REVOKE ALL ON FUNCTION ccm.webmail_inbox_state(uuid), ccm.webmail_push_targets(uuid), ccm.webmail_push_result(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ccm.webmail_inbox_state(uuid), ccm.webmail_push_targets(uuid), ccm.webmail_push_result(uuid, text)
  TO ccm_worker;
RESET ROLE;
