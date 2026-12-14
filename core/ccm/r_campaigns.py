"""API Kampagnen (Newsletter), geplanter Versand regulärer Nachrichten, Statistik. Vertrag: api/fragments/campaigns.yaml.
Alle Versandentscheidungen fallen in der Datenbank (ccm.enqueue_campaign, ccm.schedule_campaign, ccm.enqueue_message_at);
die Prüfungen hier dienen der Bedienung. Keine Öffnungs-/Klickmessung."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import psycopg
from fastapi import Depends, APIRouter, Header, Request, Response

from . import content as C
from . import db, unsub
from .app import raw_body, LIMIT, Fail, audit, body_json, client_ip, ctx, dec_cursor, enc_cursor, lim, need
from .app import _check, _load_msg, _msg_out, _org_row, _logo_url, _with_custom   # gleiche Vorabprüfung/Ausgabe wie /send
from .security import fingerprint, ip_prefix
from . import w_campaigns_plus as P
from .w_campaigns import LOCALES, pick_locale, render

router = APIRouter()
MAX_SCHEDULE_DAYS = 30
MIN_SCHEDULE_SECONDS = 60
STATUSES = ("draft", "scheduled", "sending", "sent", "cancelled", "paused")
DEFAULT_TZ = "Asia/Ho_Chi_Minh"
# Codes aus SQL, die db.STATUS nicht kennt (dort 400)
EXTRA_STATUS = {"invalid": 422, "invalid_state": 409, "conflict": 409}
MAX_SEGMENTS = 20
CAMP_COLS = ("campaign_id, version, name, status, subject, preheader, body_html, locale_variants, sender_id, audience_group_ids, "
             "audience_tags, audience_segment_ids, template_id, scheduled_at, confirmed_count, started_at, finished_at, paused_reason, "
             "last_error, stats, stats_at, created_by, created_at, updated_at")


@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _uuid(v, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _idem(key: str) -> uuid.UUID:
    try:
        return uuid.UUID(key)
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"Idempotency-Key": "uuid_required"}}) from None


def _send_at(v) -> datetime:
    try:
        t = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        raise Fail(422, "invalid", {"fields": {"send_at": "invalid"}}) from None
    if t.tzinfo is None:
        raise Fail(422, "invalid", {"fields": {"send_at": "timezone_required"}})
    t = t.astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    if t < now + timedelta(seconds=MIN_SCHEDULE_SECONDS) or t > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise Fail(422, "invalid", {"fields": {"send_at": "out_of_range"}, "max_days": MAX_SCHEDULE_DAYS})
    return t


def _unsub_ready():
    """Ohne Abmeldeschlüssel kein Newsletter (der Worker könnte keinen Abmeldelink bauen)."""
    try:
        unsub.token("check", "check@example.org")
    except RuntimeError:
        raise Fail(503, "unsubscribe_unavailable") from None


def _content_fields(d: dict, errs: dict, prefix: str = "") -> dict:
    out = {}
    if "subject" in d:
        try:
            out["subject"] = C.safe_header(str(d["subject"] or ""), 250)
            if P.dyn_validate(out["subject"]):
                errs[prefix + "subject"] = "dynamic_content_invalid"
        except ValueError:
            errs[prefix + "subject"] = "invalid"
    if "preheader" in d:
        p = str(d["preheader"] or "").strip()
        if len(p) > 200 or "\r" in p or "\n" in p:
            errs[prefix + "preheader"] = "invalid"
        out["preheader"] = p
    if "body_html" in d:
        raw = str(d["body_html"] or "")
        if len(raw) > 200_000:
            errs[prefix + "body_html"] = "too_long"
        out["body_html"] = P.clean_newsletter(raw)           # Newsletter-Layout (Tabellen, https-Bilder, Inline-CSS)
        if P.dyn_validate(out["body_html"]):
            errs[prefix + "body_html"] = "dynamic_content_invalid"
    return out


def _campaign_input(cur, d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "name" in d or not partial:
        n = str(d.get("name") or "").strip()
        if not 1 <= len(n) <= 120:
            errs["name"] = "invalid"
        out["name"] = n
    out.update(_content_fields(d, errs))
    if "locale_variants" in d:
        lv = d["locale_variants"] or {}
        if not isinstance(lv, dict) or any(k not in LOCALES or not isinstance(v, dict) for k, v in lv.items()):
            errs["locale_variants"] = "invalid"
        else:
            clean = {}
            for k, v in lv.items():
                f = _content_fields({x: v.get(x) for x in ("subject", "preheader", "body_html") if x in v}, errs, f"locale_variants.{k}.")
                f = {x: y for x, y in f.items() if y}
                if f:
                    clean[k] = f
            out["locale_variants"] = json.dumps(clean)
    if "audience" in d:
        a = d["audience"] or {}
        gids, tags = a.get("group_ids") or [], a.get("tags") or []
        sids = a.get("segment_ids") or [] if isinstance(a, dict) else []
        if not isinstance(a, dict) or not isinstance(gids, list) or len(gids) > 50 or not isinstance(tags, list) or len(tags) > 20 \
                or any(not isinstance(t, str) or len(t) > 40 for t in tags):
            errs["audience"] = "invalid"
        else:
            out["audience_group_ids"] = [_uuid(g, "audience") for g in gids]
            out["audience_tags"] = sorted({t.strip() for t in tags if t.strip()})
            if out["audience_group_ids"]:
                cur.execute("SELECT count(*) AS n FROM ccm.contact_groups WHERE group_id = ANY(%s::uuid[])", (out["audience_group_ids"],))
                if cur.fetchone()["n"] != len(set(out["audience_group_ids"])):
                    errs["audience"] = "group_not_found"
            if not isinstance(sids, list) or len(sids) > MAX_SEGMENTS:
                errs["audience"] = "invalid"
            else:
                out["audience_segment_ids"] = list(dict.fromkeys(_uuid(s, "audience") for s in sids))
                if out["audience_segment_ids"]:
                    cur.execute("SELECT count(*) AS n FROM ccm.segments WHERE segment_id = ANY(%s::uuid[])", (out["audience_segment_ids"],))
                    if cur.fetchone()["n"] != len(out["audience_segment_ids"]):
                        errs["audience"] = "segment_not_found"
    if "sender_id" in d:
        if d["sender_id"] is None:
            out["sender_id"] = None
        else:
            sid = _uuid(d["sender_id"], "sender_id")
            cur.execute("SELECT 1 FROM ccm.sender_identities WHERE sender_id = %s AND domain_status = 'verified'", (sid,))
            if not cur.fetchone():
                errs["sender_id"] = "not_found"
            out["sender_id"] = sid
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _camp_out(cur, c: dict) -> dict:
    cur.execute("""SELECT status, count(*) AS n FROM ccm.send_jobs WHERE campaign_id = %s AND NOT is_test GROUP BY status""",
                (c["campaign_id"],))
    by = {r["status"]: r["n"] for r in cur.fetchall()}
    return {"campaign_id": c["campaign_id"], "version": c["version"], "name": c["name"], "status": c["status"],
            "subject": c["subject"], "preheader": c["preheader"], "body_html": c["body_html"],
            "locale_variants": c["locale_variants"], "sender_id": c["sender_id"],
            "audience": {"group_ids": [str(x) for x in c["audience_group_ids"]], "tags": c["audience_tags"],
                         "segment_ids": [str(x) for x in c["audience_segment_ids"]]},
            "template_id": c["template_id"], "scheduled_at": c["scheduled_at"], "confirmed_count": c["confirmed_count"],
            "started_at": c["started_at"], "finished_at": c["finished_at"], "paused_reason": c["paused_reason"],
            "last_error": c["last_error"], "stats": c["stats"] or {}, "stats_at": c["stats_at"],
            "progress": {"total": sum(by.values()), "queued": by.get("queued", 0), "sending": by.get("sending", 0),
                         "sent": by.get("sent", 0), "failed": by.get("failed", 0) + by.get("unknown", 0),
                         "cancelled": by.get("cancelled", 0)},
            "created_by": str(c["created_by"]), "created_at": c["created_at"], "updated_at": c["updated_at"]}


def _load(cur, campaign_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {CAMP_COLS} FROM ccm.campaigns WHERE campaign_id = %s{' FOR UPDATE' if lock else ''}", (campaign_id,))
    c = cur.fetchone()
    if not c:
        raise Fail(404, "not_found")
    return c


def _template(cur, tid: str, user_id) -> dict:
    """Newsletter-Vorlage aus ccm.mail_templates (Strang Postfach): Organisationsvorlage oder eigene persönliche Vorlage."""
    cur.execute("""SELECT subject, body_html FROM ccm.mail_templates
                    WHERE template_id = %s AND kind = 'newsletter' AND (scope = 'org' OR owner_user_id = %s)""", (tid, user_id))
    row = cur.fetchone()
    if not row:
        raise Fail(422, "invalid", {"fields": {"template_id": "not_found"}})
    return {"subject": row["subject"] or "", "body_html": row["body_html"] or ""}


def _confirm(d: dict) -> dict:
    conf = d.get("confirm") or {}
    if not isinstance(conf, dict) or not isinstance(conf.get("version"), int) or not isinstance(conf.get("recipient_count"), int):
        raise Fail(422, "invalid", {"fields": {"confirm": "required"}})
    return conf


def _vn_phone_ok(o: dict) -> bool:
    """Rechtsvorgabe T5 (Strang Härtung, 200): Vietnam-Organisationen brauchen legal_phone für Marketing."""
    return o.get("country") != "VN" or bool((o.get("legal_phone") or "").strip())


# ---------------------------------------------------------------- Freischaltung
@router.get("/api/campaigns/features")
def campaigns_features(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        o = _org_row(cur, c["org_id"])
        cur.execute("""SELECT sender_id, from_name, from_email, is_default FROM ccm.sender_identities
                        WHERE domain_status = 'verified' ORDER BY is_default DESC, from_email""")
        senders = cur.fetchall()
    if not o["marketing_enabled"]:
        enabled, reason = False, "marketing_requires_consent"
    elif o["sending_mode"] == "locked" or o["status"] not in ("active", "onboarding"):
        enabled, reason = False, "sending_locked"
    else:
        enabled, reason = True, None
    legal = bool((o["legal_name"] or "").strip() and (o["legal_address"] or "").strip()) and _vn_phone_ok(o)
    return {"enabled": enabled, "reason": reason, "sending_mode": o["sending_mode"], "legal_info_complete": legal,
            "default_locale": o["default_locale"], "locales": list(LOCALES), "default_timezone": DEFAULT_TZ,
            "statistics": {"enabled": "stats.read" in c["permissions"], "reason": None if "stats.read" in c["permissions"] else "forbidden"},
            "scheduling": {"enabled": o["sending_mode"] != "locked", "max_days": MAX_SCHEDULE_DAYS},
            "tracking": {"opens": False, "clicks": False}, "senders": senders}


# ---------------------------------------------------------------- Kampagnen
@router.get("/api/campaigns")
def campaigns_list(req: Request, status: str = "", q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "campaigns.read")
    # Einzel-Kampagnen der Automationen (070) und A/B-Varianten (140) gehören nicht in die Liste
    where, args = ["automation_id IS NULL", "ab_parent_id IS NULL"], []
    if status:
        sts = [s for s in status.split(",") if s]
        if any(s not in STATUSES for s in sts):
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("status = ANY(%s)"); args.append(sts)
    if q:
        where.append("(lower(name) LIKE %s OR lower(subject) LIKE %s)")
        p = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        args += [p, p]
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, campaign_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT campaign_id, name, status, subject, scheduled_at, started_at, finished_at, confirmed_count, stats,
                               last_error, updated_at FROM ccm.campaigns WHERE {' AND '.join(where)}
                         ORDER BY updated_at DESC, campaign_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        from .r_campaigns_plus import list_extras          # recipients, open_rate (nur per_recipient und ab 5 erreicht)
        rows = list_extras(cur, c["org_id"], rows[:n])
    return {"items": rows, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["campaign_id"]) if more else None}


@router.post("/api/campaigns", status_code=201)
def campaigns_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 900_000)
    LIMIT.check(f"campaign:{c['user_id']}", 100, 3600)
    with _tenant(c["org_id"]) as cur:
        tpl = {}
        if d.get("template_id"):
            tid = _uuid(d["template_id"], "template_id")
            tpl = _template(cur, tid, c["user_id"])
            d = {**{k: v for k, v in tpl.items() if k not in d}, **d}
        f = _campaign_input(cur, d, partial=False)
        f["template_id"] = _uuid(d["template_id"], "template_id") if d.get("template_id") else None
        cols = ["org_id", "created_by"] + list(f)
        cur.execute(f"INSERT INTO ccm.campaigns({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {CAMP_COLS}",
                    [c["org_id"], c["user_id"]] + list(f.values()))
        row = cur.fetchone()
        audit(cur, c, "campaign.created", "campaign", str(row["campaign_id"]), {"from_template": bool(tpl)}, req)
        return _camp_out(cur, row)


@router.get("/api/campaigns/{campaign_id}")
def campaigns_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        return _camp_out(cur, _load(cur, campaign_id))


@router.patch("/api/campaigns/{campaign_id}")
def campaigns_patch(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 900_000)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    with _tenant(c["org_id"]) as cur:
        m = _load(cur, campaign_id, lock=True)
        if m["status"] != "draft":
            raise Fail(409, "not_a_draft", {"status": m["status"]})
        if m["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        f = _campaign_input(cur, {k: v for k, v in d.items() if k != "version"}, partial=True)
        assign = ", ".join(f"{k} = %s" for k in f)
        cur.execute(f"""UPDATE ccm.campaigns SET {assign + ', ' if assign else ''}version = version + 1, updated_at = now()
                        WHERE campaign_id = %s RETURNING {CAMP_COLS}""", list(f.values()) + [campaign_id])
        return _camp_out(cur, cur.fetchone())


@router.delete("/api/campaigns/{campaign_id}", status_code=204)
def campaigns_delete(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        _load(cur, campaign_id)
        cur.execute("""DELETE FROM ccm.campaigns WHERE campaign_id = %s AND status = 'draft'
                        AND NOT EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.campaign_id = %s) RETURNING campaign_id""",
                    (campaign_id, campaign_id))
        if not cur.fetchone():
            raise Fail(409, "not_a_draft")
        audit(cur, c, "campaign.deleted", "campaign", str(campaign_id), None, req)
    return Response(status_code=204)


@router.post("/api/campaigns/{campaign_id}/duplicate", status_code=201)
def campaigns_duplicate(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        _load(cur, campaign_id)
        cur.execute(f"""INSERT INTO ccm.campaigns(org_id, created_by, name, subject, preheader, body_html, locale_variants, sender_id,
                                                  audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking)
                        SELECT org_id, %s, left(name || ' (copy)', 120), subject, preheader, body_html, locale_variants, sender_id,
                               audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking FROM ccm.campaigns
                         WHERE campaign_id = %s AND ab_parent_id IS NULL
                        RETURNING {CAMP_COLS}""", (c["user_id"], campaign_id))
        row = cur.fetchone()
        if not row:
            raise Fail(409, "invalid_state", {"reason": "duplicate_parent_instead"})
        from .r_campaigns_plus import copy_plus             # Bausteine, A/B-Varianten, Umfragen
        copy_plus(cur, c["org_id"], c["user_id"], campaign_id, row["campaign_id"])
        audit(cur, c, "campaign.created", "campaign", str(row["campaign_id"]), {"duplicate_of": str(campaign_id)}, req)
        return _camp_out(cur, row)


# ---------------------------------------------------------------- Zielgruppe, Prüfung, Vorschau
def _refresh_segments(cur, org_id: str, segment_ids) -> None:
    """Segment-Stände der Zielgruppe jetzt neu berechnen (ccm.segment_snapshots), damit Prüfung, bestätigte Zahl und Versand
    denselben Stand sehen. Beim geplanten Start (Worker) gilt der Stand vom Zeitpunkt der Planung; Einwilligung und Sperrliste
    werden dort wie immer neu geprüft."""
    from .r_segments import refresh_snapshot      # Strang Segmente (060); spät importiert
    for sid in segment_ids or []:
        refresh_snapshot(cur, org_id, sid)


def _refresh_for(cur, org_id: str, camp: dict) -> dict:
    if camp["status"] == "draft":
        _refresh_segments(cur, org_id, camp["audience_segment_ids"])
    return camp


@router.post("/api/campaigns/audience/preview")
def audience_preview(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw)
    gids, tags, sids = d.get("group_ids") or [], d.get("tags") or [], d.get("segment_ids") or []
    if not isinstance(gids, list) or len(gids) > 50 or not isinstance(tags, list) or len(tags) > 20 \
            or any(not isinstance(t, str) or len(t) > 40 for t in tags) or not isinstance(sids, list) or len(sids) > MAX_SEGMENTS:
        raise Fail(422, "invalid", {"fields": {"audience": "invalid"}})
    gids = [_uuid(g, "group_ids") for g in gids]
    sids = list(dict.fromkeys(_uuid(s, "segment_ids") for s in sids))
    with _tenant(c["org_id"]) as cur:
        _refresh_segments(cur, c["org_id"], sids)          # fremde/unbekannte Segmente: 404
        cur.execute("SELECT ccm.audience_summary_v2(%s,%s::uuid[],%s::text[],%s::uuid[]) AS r", (c["org_id"], gids, tags, sids))
        return cur.fetchone()["r"]


@router.post("/api/campaigns/{campaign_id}/check")
def campaigns_check(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        _refresh_for(cur, c["org_id"], _load(cur, campaign_id))
        cur.execute("SELECT ccm.campaign_check(%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id))
        return cur.fetchone()["r"]


@router.post("/api/campaigns/{campaign_id}/preview")
def campaigns_preview(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        camp = _refresh_for(cur, c["org_id"], _load(cur, campaign_id))
        o = _org_row(cur, c["org_id"])
        idx = max(0, min(int(d.get("recipient_index") or 0), 10_000)) if isinstance(d.get("recipient_index", 0), int) else 0
        cur.execute("SELECT * FROM ccm.campaign_recipients(%s,%s) OFFSET %s LIMIT 1", (c["org_id"], campaign_id, idx))
        r = cur.fetchone() or {}
        if r:
            r = P.with_profile(cur, _with_custom(cur, [r])[0])     # {{custom.<key>}}, Bedingungen (Tags, Gruppen, …)
    loc = d.get("locale") if d.get("locale") in LOCALES else pick_locale(r.get("locale"), o["default_locale"])
    try:
        out = P.render_plus(o, camp, r, loc, f"{unsub.PUBLIC_URL}/u/preview", _logo_url(o),
                            plus={"test": True})
    except P.DynError:
        raise Fail(422, "invalid", {"fields": {"body_html": "dynamic_content_invalid"}}) from None
    return {**out, "locale": loc, "recipient": r.get("email"),
            "missing_fields": C.missing_values([camp["subject"], camp["body_html"]], C.values_for(r, o["display_name"])) if r else [],
            "legal_info_complete": bool((o["legal_name"] or "").strip() and (o["legal_address"] or "").strip()) and _vn_phone_ok(o)}


@router.post("/api/campaigns/{campaign_id}/test", status_code=202)
def campaigns_test(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw)
    emails = d.get("emails") or d.get("to") or []         # {to} (Oberfläche) oder {emails}
    if isinstance(emails, str):
        emails = [emails]
    if not isinstance(emails, list) or len(emails) > 10 or any(not isinstance(e, str) or not C.valid_email(e) for e in emails):
        raise Fail(422, "invalid", {"fields": {"emails": "invalid"}})
    _unsub_ready()
    LIMIT.check(f"ctest:{c['user_id']}", 20, 3600)
    with _tenant(c["org_id"]) as cur:
        _load(cur, campaign_id)
        cur.execute("SELECT ccm.campaign_test_send(%s,%s,%s,%s::text[],%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, [e.strip() for e in emails], ip_prefix(client_ip(req))))
        return cur.fetchone()["r"]


# ---------------------------------------------------------------- Versand
@router.post("/api/campaigns/{campaign_id}/send", status_code=202)
def campaigns_send(req: Request, campaign_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"), raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.send")
    idem = _idem(idempotency_key)
    conf = _confirm(body_json(raw))
    _unsub_ready()
    fp = fingerprint("campaign-send", str(campaign_id), conf["version"], conf["recipient_count"])
    with _tenant(c["org_id"]) as cur:
        _refresh_for(cur, c["org_id"], _load(cur, campaign_id))
        cur.execute("SELECT ccm.enqueue_campaign(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp,
                     ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
        return {**_camp_out(cur, _load(cur, campaign_id)), "replay": r.get("replay", False)}


@router.post("/api/campaigns/{campaign_id}/schedule", status_code=202)
def campaigns_schedule(req: Request, campaign_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"), raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.send")
    idem = _idem(idempotency_key)
    d = body_json(raw)
    conf = _confirm(d)
    when = _send_at(d.get("send_at"))
    _unsub_ready()
    fp = fingerprint("campaign-schedule", str(campaign_id), conf["version"], conf["recipient_count"], when.isoformat())
    with _tenant(c["org_id"]) as cur:
        _refresh_for(cur, c["org_id"], _load(cur, campaign_id))
        cur.execute("SELECT ccm.schedule_campaign(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp, when,
                     ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
        return {**_camp_out(cur, _load(cur, campaign_id)), "replay": r.get("replay", False)}


def _transition(req: Request, campaign_id, action: str):
    c = ctx(req)
    need(c, "campaigns.send")
    with _tenant(c["org_id"]) as cur:
        _load(cur, campaign_id)
        if action == "cancel":
            cur.execute("SELECT ccm.cancel_campaign(%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id))
        else:
            cur.execute("SELECT ccm.campaign_transition(%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id, action))
        cur.fetchone()
        return _camp_out(cur, _load(cur, campaign_id))


@router.post("/api/campaigns/{campaign_id}/unschedule")
def campaigns_unschedule(req: Request, campaign_id: uuid.UUID):
    return _transition(req, campaign_id, "unschedule")


@router.post("/api/campaigns/{campaign_id}/pause")
def campaigns_pause(req: Request, campaign_id: uuid.UUID):
    return _transition(req, campaign_id, "pause")


@router.post("/api/campaigns/{campaign_id}/resume")
def campaigns_resume(req: Request, campaign_id: uuid.UUID):
    return _transition(req, campaign_id, "resume")


@router.post("/api/campaigns/{campaign_id}/cancel")
def campaigns_cancel(req: Request, campaign_id: uuid.UUID):
    return _transition(req, campaign_id, "cancel")


@router.get("/api/campaigns/{campaign_id}/recipients")
def campaigns_recipients(req: Request, campaign_id: uuid.UUID, status: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "campaigns.read")
    n = lim(limit)
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    with _tenant(c["org_id"]) as cur:
        _load(cur, campaign_id)
        where, args = ["r.campaign_id = %s", "NOT j.is_test"], [campaign_id]
        if status:
            where.append("r.status = %s"); args.append(status)
        cur.execute(f"""SELECT r.email, r.name, r.status, r.detail, r.updated_at FROM ccm.message_recipients r
                         JOIN ccm.send_jobs j USING (job_id) WHERE {' AND '.join(where)} ORDER BY r.email_norm LIMIT %s OFFSET %s""",
                    args + [n + 1, offset])
        rows = cur.fetchall()
    more = len(rows) > n
    return {"items": rows[:n], "next_cursor": str(offset + n) if more else None}


# ---------------------------------------------------------------- Statistik
# Auswertungen sind teuer: je Benutzer begrenzt (60/h) und je Abfrage höchstens 5 s (sonst 503 stats_timeout)
def _stats(cur, sql: str, args: tuple):
    cur.execute("SET LOCAL statement_timeout = '5s'")
    try:
        cur.execute(sql, args)
    except psycopg.errors.QueryCanceled:
        raise Fail(503, "stats_timeout") from None
    r = cur.fetchone()["r"]
    cur.execute("SET LOCAL statement_timeout = 0")
    return r


@router.get("/api/campaigns/{campaign_id}/stats")
def campaigns_stats(req: Request, campaign_id: uuid.UUID, tz: str = DEFAULT_TZ):
    c = ctx(req)
    need(c, "campaigns.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        return _stats(cur, "SELECT ccm.campaign_stats(%s,%s,%s) AS r", (c["org_id"], campaign_id, tz[:64]))


@router.get("/api/stats/overview")
def stats_overview(req: Request, tz: str = DEFAULT_TZ):
    """Zeitraum über ?from=YYYY-MM-DD&to=YYYY-MM-DD (Kalendertage in tz, beide einschließlich). Standard: letzte 30 Tage."""
    c = ctx(req)
    need(c, "stats.read")
    qp = req.query_params
    try:
        d_to = date.fromisoformat(qp.get("to") or datetime.now(timezone.utc).date().isoformat())
        d_from = date.fromisoformat(qp.get("from") or (d_to - timedelta(days=29)).isoformat())
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"from": "invalid"}}) from None
    LIMIT.check(f"stats:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        return _stats(cur, "SELECT ccm.org_stats(%s,%s,%s,%s) AS r", (c["org_id"], d_from, d_to, tz[:64]))


# ---------------------------------------------------------------- Geplanter Versand regulärer Nachrichten
@router.post("/api/messages/{message_id}/schedule", status_code=202)
def messages_schedule(req: Request, message_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"), raw: bytes = Depends(raw_body)):
    """Wie /send, aber Jobs erst ab send_at vergebbar. Limits/Reservierung zählen beim Einreihen (heute)."""
    c = ctx(req)
    need(c, "messages.send")
    idem = _idem(idempotency_key)
    d = body_json(raw)
    conf = d.get("confirm") or {}
    if not isinstance(conf, dict) or not isinstance(conf.get("version"), int) or not isinstance(conf.get("recipient_count"), int) \
            or conf.get("classification") not in ("regular", "marketing"):
        raise Fail(422, "invalid", {"fields": {"confirm": "required"}})
    when = _send_at(d.get("send_at"))
    accepted = set(conf.get("accept_warnings") or [])
    fp = fingerprint(str(message_id), conf["version"], conf["recipient_count"], conf["classification"], sorted(accepted),
                     "schedule", when.isoformat())
    with _tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id)
        if m["state"] == "draft":
            chk = _check(cur, c, m)
            if chk["blockers"]:
                raise Fail(422, "send_blocked", {"blockers": chk["blockers"]})
            open_w = {w_["code"] for w_ in chk["warnings"]} - accepted
            if open_w:
                raise Fail(409, "confirm_mismatch", {"unaccepted_warnings": sorted(open_w)})
            # Freigabeprozess (Strang Zusammenarbeit): geplanter Versand mit Freigabe folgt später -> sofort senden (/send)
            from .r_collab import approval_rule
            rule = approval_rule(cur, c, message_id)
            if rule:
                raise Fail(409, "approval_required", {"rule": rule})
        cur.execute("SELECT ccm.enqueue_message_at(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], message_id, idem, conf["version"], conf["recipient_count"], conf["classification"],
                     fp, ip_prefix(client_ip(req)), when))
        r = cur.fetchone()["r"]
        return {**_msg_out(cur, _load_msg(cur, message_id)), "scheduled_for": r.get("send_at")}


def _scheduled_for(cur, message_id) -> datetime | None:
    cur.execute("SELECT max(not_before) AS t FROM ccm.send_jobs WHERE message_id = %s AND status = 'queued' AND not_before > now()",
                (message_id,))
    return cur.fetchone()["t"]


@router.get("/api/messages/{message_id}/schedule")
def messages_schedule_get(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with _tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id)
        return {"message_id": m["message_id"], "state": m["state"], "scheduled_for": _scheduled_for(cur, message_id)}


@router.get("/api/scheduled/messages")
def scheduled_messages(req: Request):
    """Geplante, noch nicht fällige Nachrichten (max. 100, nächste zuerst). Abbrechen über POST /api/messages/{id}/cancel."""
    c = ctx(req)
    need(c, "messages.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("""SELECT m.message_id, m.mode, m.subject, m.queued_by, max(j.not_before) AS scheduled_for, count(*) AS jobs
                         FROM ccm.messages m JOIN ccm.send_jobs j USING (message_id)
                        WHERE m.state = 'queued' AND j.status = 'queued' AND j.not_before > now()
                        GROUP BY m.message_id ORDER BY scheduled_for LIMIT 100""")
        return {"items": cur.fetchall(), "next_cursor": None}
