-- Abgleich Segmente (060) mit Sicherheitskorrektur 050: leere Zielgruppe ist nie „alle Kontakte“;
-- eine Kampagne nur mit Segmenten ist eine gültige Zielgruppe.
SET search_path = '';
SET ROLE ccm_owner;

CREATE OR REPLACE FUNCTION ccm.audience_selected(_org text, _contact uuid, _tags_of_contact text[], _group_ids uuid[], _tags text[],
                                                 _segment_ids uuid[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $f$
  SELECT EXISTS (SELECT 1 FROM ccm.contact_group_members gm
                  WHERE gm.org_id = _org AND gm.contact_id = _contact AND gm.group_id = ANY (coalesce(_group_ids, '{}'::uuid[])))
      OR _tags_of_contact && coalesce(_tags, '{}'::text[])
      OR EXISTS (SELECT 1 FROM ccm.segment_snapshots ss
                  WHERE ss.org_id = _org AND ss.contact_id = _contact AND ss.segment_id = ANY (coalesce(_segment_ids, '{}'::uuid[]))) $f$;

CREATE OR REPLACE FUNCTION ccm.campaign_blockers(o ccm.orgs, l ccm.org_limits, c ccm.campaigns, _role text, _n int, _today boolean)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = '' AS $f$
DECLARE b jsonb := '[]'::jsonb; lim record; kind text;
BEGIN
  IF _role IS NULL OR NOT EXISTS (SELECT 1 FROM ccm.role_permissions p WHERE p.role = _role AND p.permission = 'campaigns.send') THEN
    b := b || '[{"code":"permission_missing"}]'::jsonb;
  END IF;
  IF o.status NOT IN ('active','onboarding') OR l.paused_reason IS NOT NULL THEN b := b || '[{"code":"org_paused"}]'::jsonb; END IF;
  IF o.sending_mode = 'locked' THEN b := b || '[{"code":"sending_locked"}]'::jsonb; END IF;
  IF NOT o.marketing_enabled THEN b := b || '[{"code":"marketing_locked"}]'::jsonb; END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.sender_identities s
                  WHERE s.org_id = o.org_id AND s.domain_status = 'verified' AND s.api_key_enc IS NOT NULL
                    AND (s.sender_id = c.sender_id OR (c.sender_id IS NULL AND s.is_default))) THEN
    b := b || '[{"code":"sender_missing"}]'::jsonb;
  END IF;
  IF coalesce(btrim(o.legal_name), '') = '' OR coalesce(btrim(o.legal_address), '') = '' THEN
    b := b || '[{"code":"legal_info_missing"}]'::jsonb;
  END IF;
  -- Ohne Gruppe, Tag und Segment gibt es keine Zielgruppe (keine Option „alle Kontakte“)
  IF coalesce(cardinality(c.audience_group_ids), 0) = 0 AND coalesce(cardinality(c.audience_tags), 0) = 0
     AND coalesce(cardinality(c.audience_segment_ids), 0) = 0 THEN
    b := b || '[{"code":"audience_required"}]'::jsonb;
  END IF;
  IF btrim(c.subject) = '' THEN b := b || '[{"code":"subject_required"}]'::jsonb; END IF;
  IF btrim(regexp_replace(c.body_html, '<[^>]*>', '', 'g')) = '' THEN b := b || '[{"code":"body_required"}]'::jsonb; END IF;
  IF coalesce(_n, 0) = 0 THEN
    b := b || '[{"code":"no_recipients"}]'::jsonb;
  ELSE
    SELECT * INTO lim FROM ccm.effective_limits(o.org_id);
    kind := CASE WHEN l.warmup_stage < 10 THEN 'warmup' ELSE 'daily' END;
    IF _n > lim.daily_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', kind, 'exceeds_daily_cap', true,
                 'required', _n, 'daily_cap', lim.daily_cap));
    ELSIF _today AND lim.used_today + _n > lim.daily_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', kind, 'exceeds_daily_cap', false,
                 'required', _n, 'daily_cap', lim.daily_cap, 'remaining', greatest(lim.daily_cap - lim.used_today, 0),
                 'resets_at', lim.resets_at));
    ELSIF lim.used_month + _n > lim.monthly_cap THEN
      b := b || jsonb_build_array(jsonb_build_object('code', 'limit_reached', 'limit', 'monthly', 'required', _n,
                 'remaining', greatest(lim.monthly_cap - lim.used_month, 0)));
    END IF;
  END IF;
  RETURN b;
END $f$;

RESET ROLE;
