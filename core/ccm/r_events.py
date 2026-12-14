"""API Veranstaltungen: Einladungen mit Zu-/Absagen und Erinnerungen (Vertrag: api/fragments/events.yaml).
- Veranstaltungen (CRUD, veröffentlichen, absagen mit optionaler Absagemail), Eingeladene (Kontakte, Gruppen, Tags),
  Einladungsversand (Bestätigung der Anzahl + Idempotency-Key), Rückmelde-Board, Statistik, CSV-Export, Vorschau, ICS.
- Öffentliche Seiten ohne Anmeldung: GET/POST /e/{org}/{token} (Rückmeldung, en/de/vi, ohne JavaScript, CSP mit Nonce),
  GET /e/{org}/{token}/event.ics. GET ändert nie etwas (Link-Scanner); gespeichert wird nur per POST.
Versand: ausschließlich über ccm.enqueue_message (eine reguläre Einzelnachricht je Eingeladenem, siehe w_events.py)."""
from __future__ import annotations

import csv
import html
import io
import json
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse

from . import content as C
from . import db
from .app import LIMIT, Fail, audit, body_json, client_ip, ctx, dec_cursor, enc_cursor, lim, need, raw_body
from .app import _logo_url, _org_row
from .security import fingerprint, ip_prefix
from .w_events import (EVENT_SQL, LOCALES, STATUSES, T, event_ics, fmt_point, fmt_when, ics_filename, pick_locale,
                       render_mail, rsvp_token, rsvp_token_hash)

router = APIRouter()

EXTRA_STATUS = {"invalid": 422, "invalid_state": 409, "conflict": 409, "feature_disabled": 403}
ORG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")
URL_RE = re.compile(r"^https://[^\s<>\"\\]+$")
REF_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_INVITEES = 5000
MAX_OFFSETS, MAX_OFFSET_HOURS = 5, 2160
EVENT_STATUSES = ("draft", "published", "cancelled")
EV_COLS = ("event_id, title, description_html, starts_at, ends_at, timezone, location, online_url, capacity, rsvp_deadline, "
           "allow_plus_ones, status, external_ref, invitation_subject, invitation_html, reminder_offsets, reminder_include_tentative, "
           "cancel_reason, version, published_at, cancelled_at, created_by, created_at, updated_at")
INV_COLS = ("i.invitee_id, i.contact_id, i.email_norm AS email, i.name, i.status, i.plus_ones, i.comment, i.responded_at, "
            "i.response_by, i.invited_at, i.created_at")


# ---------------------------------------------------------------- Hilfen
@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _gate(cur, org_id: str):
    cur.execute("SELECT ccm.org_feature(%s, 'events') AS ok", (org_id,))
    if not cur.fetchone()["ok"]:
        raise Fail(403, "feature_disabled")


def _ip(req: Request) -> str | None:
    return ip_prefix(client_ip(req))


def _uuid(v, field: str) -> str:
    try:
        return str(uuid.UUID(str(v)))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _dt(v, field: str, errs: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        errs[field] = "invalid"
        return None
    if t.tzinfo is None:
        errs[field] = "timezone_required"
        return None
    return t.astimezone(timezone.utc)


def _line(v, field: str, mx: int, errs: dict, required: bool = False) -> str | None:
    s = "" if v is None else str(v).strip()
    if required and not s:
        errs[field] = "required"
    elif len(s) > mx or re.search(r"[\x00-\x1f\x7f]", s):
        errs[field] = "invalid"
    return s or None


def _event_input(cur, d: dict, partial: bool, cur_ev: dict | None = None) -> dict:
    out, errs = {}, {}
    if "title" in d or not partial:
        out["title"] = _line(d.get("title"), "title", 200, errs, required=True)
    if "description_html" in d:
        raw = str(d.get("description_html") or "")
        if len(raw) > 50000:
            errs["description_html"] = "too_long"
        out["description_html"] = C.clean_html(raw)
    for f in ("starts_at", "ends_at"):
        if f in d or not partial:
            out[f] = _dt(d.get(f), f, errs)
    if "timezone" in d or not partial:
        tz = str(d.get("timezone") or "UTC").strip()
        if not TZ_RE.match(tz) or len(tz) > 64:
            errs["timezone"] = "invalid"
        else:
            cur.execute("SELECT 1 FROM pg_timezone_names WHERE name = %s", (tz,))
            if not cur.fetchone():
                errs["timezone"] = "invalid"
        out["timezone"] = tz
    if "location" in d:
        out["location"] = _line(d.get("location"), "location", 300, errs)
    if "online_url" in d:
        u = str(d.get("online_url") or "").strip()
        if u and (len(u) > 500 or not URL_RE.match(u)):
            errs["online_url"] = "https_required"
        out["online_url"] = u or None
    if "capacity" in d:
        c = d.get("capacity")
        if c is not None and (not isinstance(c, int) or isinstance(c, bool) or not 1 <= c <= 100000):
            errs["capacity"] = "invalid"
        out["capacity"] = c
    if "rsvp_deadline" in d:
        out["rsvp_deadline"] = _dt(d["rsvp_deadline"], "rsvp_deadline", errs) if d.get("rsvp_deadline") else None
    if "allow_plus_ones" in d:
        p = d.get("allow_plus_ones")
        if not isinstance(p, int) or isinstance(p, bool) or not 0 <= p <= 5:
            errs["allow_plus_ones"] = "invalid"
        out["allow_plus_ones"] = p
    if "external_ref" in d:
        r = d.get("external_ref") or {}
        if not isinstance(r, dict) or len(r) > 10 or any(
                not REF_KEY.match(str(k)) or not (v is None or (isinstance(v, str) and len(v) <= 300 and not re.search(r"[\x00-\x1f]", v)))
                for k, v in r.items()):
            errs["external_ref"] = "invalid"
        else:
            out["external_ref"] = json.dumps({k: v for k, v in r.items() if v})
    if "invitation_subject" in d:
        out["invitation_subject"] = _line(d.get("invitation_subject"), "invitation_subject", 200, errs) or ""
    if "invitation_html" in d:
        raw = str(d.get("invitation_html") or "")
        if len(raw) > 50000:
            errs["invitation_html"] = "too_long"
        out["invitation_html"] = C.clean_html(raw)
    if "reminder_offsets" in d:
        o = d.get("reminder_offsets") or []
        if not isinstance(o, list) or len(o) > MAX_OFFSETS or any(
                not isinstance(x, int) or isinstance(x, bool) or not 1 <= x <= MAX_OFFSET_HOURS for x in o):
            errs["reminder_offsets"] = "invalid"
        else:
            out["reminder_offsets"] = sorted(set(o), reverse=True)
    if "reminder_include_tentative" in d:
        if not isinstance(d["reminder_include_tentative"], bool):
            errs["reminder_include_tentative"] = "invalid"
        out["reminder_include_tentative"] = bool(d["reminder_include_tentative"])
    # Zeitbezüge im Gesamtbild prüfen
    s = out.get("starts_at", (cur_ev or {}).get("starts_at"))
    e = out.get("ends_at", (cur_ev or {}).get("ends_at"))
    dl = out.get("rsvp_deadline", (cur_ev or {}).get("rsvp_deadline"))
    if s and e and "starts_at" not in errs and "ends_at" not in errs:
        if e <= s:
            errs["ends_at"] = "before_start"
        elif (e - s).days > 31:
            errs["ends_at"] = "too_long"
    if dl and e and "rsvp_deadline" not in errs and dl > e:
        errs["rsvp_deadline"] = "after_end"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _load(cur, event_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {EV_COLS} FROM ccm.events WHERE event_id = %s" + (" FOR UPDATE" if lock else ""), (str(event_id),))
    e = cur.fetchone()
    if not e:
        raise Fail(404, "not_found")
    return e


def _counts(cur, event_ids: list) -> dict:
    if not event_ids:
        return {}
    cur.execute("""SELECT event_id, status, count(*) AS n, coalesce(sum(plus_ones) FILTER (WHERE status = 'accepted'), 0) AS plus
                     FROM ccm.event_invitees WHERE event_id = ANY(%s::uuid[]) GROUP BY event_id, status""", ([str(x) for x in event_ids],))
    out: dict = {}
    for r in cur.fetchall():
        c = out.setdefault(str(r["event_id"]), {**{s: 0 for s in STATUSES}, "total": 0, "seats_taken": 0})
        c[r["status"]] = r["n"]
        c["total"] += r["n"]
        if r["status"] == "accepted":
            c["seats_taken"] = r["n"] + int(r["plus"])
    return out


def _out(e: dict, counts: dict | None = None) -> dict:
    o = dict(e)
    o["counts"] = (counts or {}).get(str(e["event_id"])) or {**{s: 0 for s in STATUSES}, "total": 0, "seats_taken": 0}
    return o


def _org(cur, org_id: str) -> dict:
    return _org_row(cur, org_id)


# ---------------------------------------------------------------- Veranstaltungen
@router.get("/api/events/features")
def events_features(req: Request):
    c = ctx(req)
    need(c, "events.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.org_feature(%s, 'events') AS ok", (c["org_id"],))
        ok = cur.fetchone()["ok"]
    return {"enabled": ok, "reason": None if ok else "feature_disabled", "max_invitees": MAX_INVITEES,
            "max_reminders": MAX_OFFSETS, "max_reminder_offset_hours": MAX_OFFSET_HOURS, "max_plus_ones": 5,
            "locales": list(LOCALES), "public_path": "/e/"}


@router.get("/api/events")
def events_list(req: Request, status: str = "", q: str = "", when: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "events.read")
    where, args = ["TRUE"], []
    if status:
        if status not in EVENT_STATUSES:
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("status = %s")
        args.append(status)
    if when:
        if when not in ("upcoming", "past"):
            raise Fail(422, "invalid", {"fields": {"when": "invalid"}})
        where.append("ends_at >= now()" if when == "upcoming" else "ends_at < now()")
    if q:
        where.append("title ILIKE %s ESCAPE '\\'")
        args.append("%" + re.sub(r"([\\%_])", r"\\\1", q[:100]) + "%")
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(starts_at, event_id) < (%s, %s)")
        args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        cur.execute(f"SELECT {EV_COLS} FROM ccm.events WHERE {' AND '.join(where)} ORDER BY starts_at DESC, event_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        cnt = _counts(cur, [r["event_id"] for r in rows])
    return {"items": [_out(r, cnt) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["starts_at"], rows[-1]["event_id"]) if more and rows else None}


@router.post("/api/events", status_code=201)
def events_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "events.write")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        f = _event_input(cur, d, partial=False)
        cols = list(f.keys()) + ["org_id", "created_by"]
        vals = list(f.values()) + [c["org_id"], c["user_id"]]
        if "events.send" in c["permissions"]:
            cols.append("reminder_user")
            vals.append(c["user_id"])
        cur.execute(f"INSERT INTO ccm.events({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(vals))}) RETURNING event_id", vals)
        eid = cur.fetchone()["event_id"]
        audit(cur, c, "event.created", "event", str(eid), {}, req)
        return _out(_load(cur, eid))


@router.get("/api/events/{event_id}")
def events_get(req: Request, event_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.read")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id)
        return _out(e, _counts(cur, [e["event_id"]]))


@router.patch("/api/events/{event_id}")
def events_patch(req: Request, event_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "events.write")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id, lock=True)
        if e["status"] == "cancelled":
            raise Fail(409, "invalid_state", {"status": "cancelled"})
        if "version" in d and d["version"] != e["version"]:
            raise Fail(409, "version_conflict", {"version": e["version"]})
        f = _event_input(cur, d, partial=True, cur_ev=e)
        if not f:
            return _out(e, _counts(cur, [e["event_id"]]))
        if ("reminder_offsets" in f or "reminder_include_tentative" in f) and "events.send" in c["permissions"]:
            f["reminder_user"] = c["user_id"]      # wer Erinnerungen einstellt, ist für ihren Versand verantwortlich
        sets = ", ".join(f"{k} = %s" for k in f) + ", version = version + 1, updated_at = now()"
        cur.execute(f"UPDATE ccm.events SET {sets} WHERE event_id = %s", list(f.values()) + [str(event_id)])
        audit(cur, c, "event.updated", "event", str(event_id), {"fields": sorted(k for k in f if k != "reminder_user")}, req)
        e = _load(cur, event_id)
        return _out(e, _counts(cur, [e["event_id"]]))


@router.delete("/api/events/{event_id}", status_code=204)
def events_delete(req: Request, event_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.write")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id, lock=True)
        if e["status"] == "published":
            raise Fail(409, "invalid_state", {"status": "published", "hint": "cancel_first"})
        cur.execute("DELETE FROM ccm.events WHERE event_id = %s", (str(event_id),))
        audit(cur, c, "event.deleted", "event", str(event_id), {"status": e["status"]}, req)
    return Response(status_code=204)


@router.post("/api/events/{event_id}/publish")
def events_publish(req: Request, event_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.write")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute("SELECT ccm.event_publish(%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], str(event_id), _ip(req)))
        cur.fetchone()
        e = _load(cur, event_id)
        return _out(e, _counts(cur, [e["event_id"]]))


@router.post("/api/events/{event_id}/cancel")
def events_cancel(req: Request, event_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "events.write")
    d = body_json(raw)
    notify = d.get("notify", False)
    if not isinstance(notify, bool):
        raise Fail(422, "invalid", {"fields": {"notify": "invalid"}})
    if notify:
        need(c, "events.send")
    reason = d.get("reason") or ""
    if not isinstance(reason, str) or len(reason) > 500:
        raise Fail(422, "invalid", {"fields": {"reason": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute("SELECT ccm.event_cancel(%s,%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], str(event_id), notify, reason, _ip(req)))
        r = cur.fetchone()["r"]
        e = _load(cur, event_id)
        return {**_out(e, _counts(cur, [e["event_id"]])), "result": r}


# ---------------------------------------------------------------- Eingeladene
@router.get("/api/events/{event_id}/invitees")
def invitees_list(req: Request, event_id: uuid.UUID, status: str = "", q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "events.read")
    where, args = ["i.event_id = %s"], [str(event_id)]
    if status:
        if status not in STATUSES:
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("i.status = %s")
        args.append(status)
    if q:
        where.append("(i.email_norm ILIKE %s ESCAPE '\\' OR coalesce(i.name,'') ILIKE %s ESCAPE '\\')")
        pat = "%" + re.sub(r"([\\%_])", r"\\\1", q[:100]) + "%"
        args += [pat, pat]
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(i.created_at, i.invitee_id) < (%s, %s)")
        args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute(f"""SELECT {INV_COLS}, lm.kind AS last_mail_kind, lm.status AS last_mail_status, lm.last_error AS last_mail_error
                          FROM ccm.event_invitees i
                          LEFT JOIN LATERAL (SELECT kind, status, last_error FROM ccm.event_mailings x WHERE x.invitee_id = i.invitee_id
                                              ORDER BY x.created_at DESC LIMIT 1) lm ON TRUE
                         WHERE {' AND '.join(where)} ORDER BY i.created_at DESC, i.invitee_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        cnt = _counts(cur, [event_id]).get(str(event_id)) or {**{s: 0 for s in STATUSES}, "total": 0, "seats_taken": 0}
    items = [{**{k: v for k, v in r.items() if not k.startswith("last_mail")},
              "last_mail": {"kind": r["last_mail_kind"], "status": r["last_mail_status"], "error": r["last_mail_error"]}
              if r["last_mail_kind"] else None} for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["invitee_id"]) if more and rows else None,
            "counts": cnt}


@router.post("/api/events/{event_id}/invitees")
def invitees_add(req: Request, event_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "events.write")
    d = body_json(raw)
    cids, gids, tags = d.get("contact_ids") or [], d.get("group_ids") or [], d.get("tags") or []
    if not isinstance(cids, list) or len(cids) > MAX_INVITEES or not isinstance(gids, list) or len(gids) > 50 \
            or not isinstance(tags, list) or len(tags) > 20 or any(not isinstance(t, str) or len(t) > 40 for t in tags):
        raise Fail(422, "invalid", {"fields": {"selection": "invalid"}})
    cids = [_uuid(x, "contact_ids") for x in cids]
    gids = [_uuid(x, "group_ids") for x in gids]
    tags = sorted({t.strip() for t in tags if t.strip()})
    if not (cids or gids or tags):
        raise Fail(422, "invalid", {"fields": {"selection": "required"}})
    org = c["org_id"]
    with _tenant(org) as cur:
        _gate(cur, org)
        e = _load(cur, event_id, lock=True)
        if e["status"] == "cancelled":
            raise Fail(409, "invalid_state", {"status": "cancelled"})
        if gids:
            cur.execute("SELECT count(*) AS n FROM ccm.contact_groups WHERE group_id = ANY(%s::uuid[])", (gids,))
            if cur.fetchone()["n"] != len(set(gids)):
                raise Fail(422, "invalid", {"fields": {"group_ids": "not_found"}})
        cur.execute("""SELECT DISTINCT ON (c.email_norm) c.contact_id, c.email_norm, c.first_name, c.last_name FROM ccm.contacts c
                        WHERE c.contact_id = ANY(%s::uuid[]) OR c.tags && %s::text[]
                           OR EXISTS (SELECT 1 FROM ccm.contact_group_members g WHERE g.contact_id = c.contact_id
                                       AND g.group_id = ANY(%s::uuid[]))
                        ORDER BY c.email_norm LIMIT %s""", (cids, tags, gids, MAX_INVITEES + 1))
        found = cur.fetchall()
        if cids:
            have = {str(r["contact_id"]) for r in found}
            missing = [x for x in cids if x not in have]
            if missing and len(found) <= MAX_INVITEES:
                raise Fail(422, "invalid", {"fields": {"contact_ids": "not_found"}, "count": len(missing)})
        cur.execute("SELECT email_norm FROM ccm.event_invitees WHERE event_id = %s", (str(event_id),))
        existing = {r["email_norm"] for r in cur.fetchall()}
        new = [r for r in found if r["email_norm"] not in existing]
        if len(existing) + len(new) > MAX_INVITEES:
            raise Fail(422, "invalid", {"fields": {"selection": "too_many"}, "max": MAX_INVITEES})
        rows = []
        for r in new:
            iid = uuid.uuid4()
            name = " ".join(x for x in ((r["first_name"] or "").strip(), (r["last_name"] or "").strip()) if x)[:170] or None
            rows.append((str(iid), org, str(event_id), str(r["contact_id"]), r["email_norm"], name,
                         rsvp_token_hash(rsvp_token(org, iid, 1)), c["user_id"]))
        if rows:
            cur.executemany("""INSERT INTO ccm.event_invitees(invitee_id, org_id, event_id, contact_id, email_norm, name, token_hash, added_by)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
        audit(cur, c, "event.invitees_added", "event", str(event_id), {"added": len(rows), "already": len(found) - len(new)}, req)
        return {"added": len(rows), "already_invited": len(found) - len(new), "total": len(existing) + len(rows)}


@router.patch("/api/events/{event_id}/invitees/{invitee_id}")
def invitees_edit(req: Request, event_id: uuid.UUID, invitee_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Manuelle Änderung durch Veranstalter (protokolliert). Kapazität wird hier bewusst nicht erzwungen."""
    c = ctx(req)
    need(c, "events.write")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute(f"SELECT {INV_COLS} FROM ccm.event_invitees i WHERE i.event_id = %s AND i.invitee_id = %s",
                    (str(event_id), str(invitee_id)))
        cur_inv = cur.fetchone()
        if not cur_inv:
            raise Fail(404, "not_found")
        st = d.get("status", cur_inv["status"])
        plus = d.get("plus_ones", cur_inv["plus_ones"])
        comment = d.get("comment", cur_inv["comment"])
        if st not in STATUSES or not isinstance(plus, int) or isinstance(plus, bool) \
                or (comment is not None and (not isinstance(comment, str) or len(comment) > 500)):
            raise Fail(422, "invalid", {"fields": {"response": "invalid"}})
        cur.execute("SELECT ccm.event_response_edit(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], str(event_id), str(invitee_id), st, plus, comment, _ip(req)))
        r = cur.fetchone()["r"]
        cur.execute(f"SELECT {INV_COLS} FROM ccm.event_invitees i WHERE i.invitee_id = %s", (str(invitee_id),))
        return {**cur.fetchone(), "result": r["result"]}


@router.delete("/api/events/{event_id}/invitees/{invitee_id}", status_code=204)
def invitees_remove(req: Request, event_id: uuid.UUID, invitee_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.write")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute("DELETE FROM ccm.event_invitees WHERE event_id = %s AND invitee_id = %s RETURNING invitee_id",
                    (str(event_id), str(invitee_id)))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "event.invitee_removed", "event_invitee", str(invitee_id), {"event": str(event_id)}, req)
    return Response(status_code=204)


# ---------------------------------------------------------------- Einladungen senden
@router.get("/api/events/{event_id}/send-check")
def send_check(req: Request, event_id: uuid.UUID, resend: bool = False):
    c = ctx(req)
    need(c, "events.read")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id)
        cur.execute("SELECT ccm.event_invite_check(%s,%s,%s) AS r", (c["org_id"], str(event_id), resend))
        r = cur.fetchone()["r"]
        cur.execute("""SELECT o.status, o.sending_mode, l.paused_reason IS NOT NULL AS paused,
                              EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.is_default AND s.domain_status = 'verified') AS sender_ok
                         FROM ccm.orgs o JOIN ccm.org_limits l USING (org_id) WHERE o.org_id = %s""", (c["org_id"],))
        o = cur.fetchone()
    blockers = []
    if e["status"] != "published":
        blockers.append({"code": "event_not_published"})
    elif e["starts_at"] <= datetime.now(timezone.utc):
        blockers.append({"code": "event_started"})
    if o["sending_mode"] == "locked" or not o["sender_ok"]:
        blockers.append({"code": "sending_locked"})
    if o["paused"] or o["status"] not in ("active", "onboarding"):
        blockers.append({"code": "org_paused"})
    if not int(r["recipient_count"]):
        blockers.append({"code": "no_recipients"})
    if "events.send" not in c["permissions"]:
        blockers.append({"code": "permission_missing"})
    return {"recipient_count": int(r["recipient_count"]), "skipped": r["skipped"], "sending_mode": r["sending_mode"],
            "resend": resend, "blockers": blockers, "version": e["version"]}


@router.post("/api/events/{event_id}/send-invitations", status_code=202)
def send_invitations(req: Request, event_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"),
                     raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "events.send")
    try:
        idem = uuid.UUID(idempotency_key)
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"Idempotency-Key": "uuid_required"}}) from None
    d = body_json(raw)
    conf = d.get("confirm") or {}
    resend = d.get("resend", False)
    if not isinstance(conf, dict) or not isinstance(conf.get("recipient_count"), int) or not isinstance(resend, bool):
        raise Fail(422, "invalid", {"fields": {"confirm": "required"}})
    fp = fingerprint("event-invitations", str(event_id), conf["recipient_count"], resend)
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute("SELECT ccm.event_send_invitations(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], str(event_id), str(idem), conf["recipient_count"], resend, fp, _ip(req)))
        return cur.fetchone()["r"]


# ---------------------------------------------------------------- Auswertung, Export, Vorschau, ICS
@router.get("/api/events/{event_id}/stats")
def events_stats(req: Request, event_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.read")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id)
        cur.execute("SELECT ccm.event_stats(%s,%s) AS s", (c["org_id"], str(event_id)))
        s = cur.fetchone()["s"] or {}
    by = {st: 0 for st in STATUSES}
    by.update(s.get("by_status") or {})
    return {"event_id": e["event_id"], "status": e["status"], "capacity": e["capacity"], "invitees": s.get("invitees", 0),
            "by_status": by, "seats_taken": s.get("seats_taken", 0), "plus_ones": s.get("plus_ones", 0),
            "seats_left": None if e["capacity"] is None else max(e["capacity"] - int(s.get("seats_taken", 0)), 0),
            "not_yet_invited": s.get("not_yet_invited", 0), "mailings": s.get("mailings") or {}}


def csv_safe(v) -> str:
    """Gegen CSV-/Formel-Injection: Werte, die (auch nach Leerraum) mit =, +, -, @ beginnen oder mit Tab/CR, bekommen ein '."""
    s = "" if v is None else str(v)
    return "'" + s if (s[:1] in ("\t", "\r", "\n") or s.lstrip()[:1] in ("=", "+", "-", "@")) else s


EXPORT_HEADER = ["name", "email", "status", "plus_ones", "comment", "responded_at", "response_by", "invited_at"]


@router.get("/api/events/{event_id}/export.csv")
def events_export(req: Request, event_id: uuid.UUID, status: str = ""):
    c = ctx(req)
    need(c, "events.write")         # enthält Adressen und Kommentare
    LIMIT.check(f"evexport:{c['org_id']}", 30, 3600)
    if status and status not in STATUSES:
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        e = _load(cur, event_id)
        cur.execute(f"""SELECT {INV_COLS} FROM ccm.event_invitees i WHERE i.event_id = %s AND (%s = '' OR i.status = %s)
                         ORDER BY i.status, lower(coalesce(i.name, i.email_norm))""", (str(event_id), status, status))
        rows = cur.fetchall()
        audit(cur, c, "event.exported", "event", str(event_id), {"count": len(rows), "status": status or None}, req)
    buf = io.StringIO()
    wr = csv.writer(buf, lineterminator="\r\n")
    wr.writerow(EXPORT_HEADER)
    for r in rows:
        wr.writerow([csv_safe(x) for x in (r["name"], r["email"], r["status"], r["plus_ones"], r["comment"],
                                            r["responded_at"].isoformat() if r["responded_at"] else "", r["response_by"],
                                            r["invited_at"].isoformat() if r["invited_at"] else "")])
    name = f"event-{re.sub(r'[^A-Za-z0-9-]+', '-', e['title'])[:40].strip('-') or 'export'}-{datetime.now(timezone.utc):%Y%m%d}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/events/{event_id}/preview")
def events_preview(req: Request, event_id: uuid.UUID, kind: str = "invitation", locale: str = "en"):
    c = ctx(req)
    need(c, "events.read")
    if kind not in ("invitation", "reminder", "cancellation") or locale not in LOCALES:
        raise Fail(422, "invalid", {"fields": {"kind" if kind not in ("invitation", "reminder", "cancellation") else "locale": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute(EVENT_SQL, (str(event_id),))
        ev = cur.fetchone()
        o = _org(cur, c["org_id"])
    subject, body = render_mail(kind, o, ev, {"status": "accepted", "plus_ones": 0}, locale, None)
    vals = C.values_for({"first_name": "", "last_name": "", "email": ""}, o["display_name"])
    body = C.fill(body, vals, escape=True)
    return {"subject": C.fill(subject, vals, escape=False), "html": C.layout(o, body, _logo_url(o)),
            "text": C.html_to_text(body) + C.text_footer(o), "attachment": ics_filename(ev["title"])}


@router.get("/api/events/{event_id}/event.ics")
def events_ics(req: Request, event_id: uuid.UUID):
    c = ctx(req)
    need(c, "events.read")
    with _tenant(c["org_id"]) as cur:
        _gate(cur, c["org_id"])
        _load(cur, event_id)
        cur.execute(EVENT_SQL, (str(event_id),))
        ev = cur.fetchone()
        o = _org(cur, c["org_id"])
    return Response(event_ics(ev, o), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{ics_filename(ev["title"])}"'})


# ================================================================= Öffentliche Rückmeldeseite /e/{org}/{token}
PAGE_CSS = """*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#1d2433;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:600px;margin:5vh auto;padding:0 16px}.card{background:#fff;border-radius:10px;border-top:4px solid var(--brand);padding:28px 24px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.org{display:flex;align-items:center;gap:12px;margin-bottom:18px;font-weight:600}.org img{max-height:48px;max-width:180px}
h1{font-size:1.45rem;margin:0 0 12px}h2{font-size:1.1rem;margin:22px 0 10px}p{margin:0 0 12px}.meta p{margin:0 0 6px}
.note{background:#eef4fb;border-radius:6px;padding:10px 12px}.warn{background:#fff4e5}
fieldset{border:0;padding:0;margin:0 0 14px}legend{font-weight:600;margin-bottom:6px}label.opt{display:block;padding:8px 10px;border:1px solid #d5dbe5;border-radius:6px;margin-bottom:6px;cursor:pointer}
select,textarea{font:inherit;width:100%;padding:8px;border:1px solid #c5ccd8;border-radius:6px}textarea{min-height:80px}
button{background:var(--brand);color:#fff;border:0;border-radius:6px;padding:12px 22px;font:inherit;font-weight:600;cursor:pointer;margin-top:8px}
button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{outline:3px solid #1d2433;outline-offset:2px}
.desc{margin:14px 0}.small{font-size:.85rem;color:#6b7385}footer{margin-top:16px;font-size:.8rem;color:#6b7385}footer a{color:#6b7385;margin-right:10px}"""


def _pick_lang(req: Request, explicit: str | None, contact_locale: str | None, org: dict | None) -> str:
    for v in (explicit, contact_locale):
        lv = (v or "").strip().lower()[:2]
        if lv in LOCALES:
            return lv
    best = []
    for part in (req.headers.get("accept-language") or "").split(",")[:20]:
        tag, _, q = part.strip().partition(";")
        try:
            qv = float(q.strip()[2:]) if q.strip().startswith("q=") else 1.0
        except ValueError:
            qv = 0.0
        lv = tag.strip().lower()[:2]
        if lv in LOCALES:
            best.append((qv, lv))
    if best:
        return max(best, key=lambda x: x[0])[1]
    dl = (org or {}).get("default_locale")
    return dl if dl in LOCALES else "en"


def _html_page(org: dict | None, lang: str, title: str, inner: str, status: int = 200, path: str = "") -> HTMLResponse:
    e = html.escape
    nonce = secrets.token_urlsafe(16)
    color = (org or {}).get("primary_color") or "#0a7fd6"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#0a7fd6"
    head = ""
    if org:
        logo = f'<img src="/brand/{e(org["org_id"])}/logo.png" alt="">' if org.get("has_logo") else ""
        head = f'<div class="org">{logo}<span>{e(org["display_name"])}</span></div>'
    legal = " · ".join(e(x) for x in ((org or {}).get("legal_name"), (org or {}).get("legal_address")) if x)
    langs = " ".join(f'<a href="{e(path)}?lang={k}" lang="{k}">{e(T[k]["lang"])}</a>' for k in LOCALES) if path else ""
    doc = (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<meta name="robots" content="noindex,nofollow"><meta name="referrer" content="no-referrer"><title>{e(title)}</title>'
           f'<style nonce="{nonce}">:root{{--brand:{color}}}{PAGE_CSS}</style></head>'
           f'<body><main><div class="card">{head}{inner}</div>'
           f'<footer>{legal}{"<br>" if legal and langs else ""}{langs}</footer></main></body></html>')
    r = HTMLResponse(doc, status_code=status)
    # _PublicPages (r_contacts) setzt diesen Wert als Content-Security-Policy, sobald /e/ in seiner Präfixliste steht
    r.headers["X-CCM-Page-CSP"] = (f"default-src 'none'; style-src 'nonce-{nonce}'; img-src 'self'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'")
    return r


def _invalid(req: Request, status: int = 404) -> HTMLResponse:
    lang = _pick_lang(req, req.query_params.get("lang"), None, None)
    t = T[lang]
    return _html_page(None, lang, t["invalid_title"], f"<h1>{html.escape(t['invalid_title'])}</h1><p>{html.escape(t['invalid'])}</p>",
                      status=status)


def _public(org_id: str, tok: str):
    """-> (org, view) oder (None, None). Nur gültige Form; Mandantenkontext aus der URL, Berechtigung = Token."""
    if not ORG_RE.match(org_id or "") or not TOKEN_RE.match(tok or ""):
        return None, None
    with db.tenant(org_id) as cur:
        cur.execute("SELECT * FROM ccm.public_org(%s)", (org_id,))
        o = cur.fetchone()
        if not o:
            return None, None
        cur.execute("SELECT * FROM ccm.event_rsvp_view(%s,%s)", (org_id, rsvp_token_hash(tok)))
        v = cur.fetchone()
    return (o, v) if v else (None, None)


def _rsvp_page(req: Request, o: dict, v: dict, lang: str, path: str, notice: str | None = None, notice_warn: bool = False,
               preselect: str | None = None, status: int = 200) -> HTMLResponse:
    t, e = T[lang], html.escape
    when = fmt_when(v["starts_local"], v["ends_local"], v["timezone"], lang)
    parts = [f"<h1>{e(v['title'])}</h1>"]
    if notice:
        parts.append(f'<p class="note{" warn" if notice_warn else ""}" role="status">{e(notice)}</p>')
    meta = [f"<p><strong>{e(t['when'])}:</strong> {e(when)}</p>"]
    if v["location"]:
        meta.append(f"<p><strong>{e(t['where'])}:</strong> {e(v['location'])}</p>")
    if v["online_url"] and v["event_status"] == "published":
        u = e(v["online_url"])
        meta.append(f'<p><strong>{e(t["online"])}:</strong> <a href="{u}" rel="noopener noreferrer">{u}</a></p>')
    parts.append('<div class="meta">' + "".join(meta) + "</div>")
    if v["description_html"]:
        parts.append(f'<div class="desc">{v["description_html"]}</div>')       # beim Speichern bereinigt (nh3)
    st_label = t.get(f"s_{v['status']}", v["status"])
    resp = t["current"].format(s=st_label) + (f" · {t['plus'].format(n=v['plus_ones'])}" if v["plus_ones"] else "")
    parts.append(f"<p><strong>{e(resp)}</strong></p>")
    if v["event_status"] == "cancelled":
        parts.append(f'<p class="note warn">{e(t["closed_cancelled"])}</p>')
        if v["cancel_reason"]:
            parts.append(f"<p>{e(t['reason'])} {e(v['cancel_reason'])}</p>")
    elif not v["open"]:
        parts.append(f'<p class="note warn">{e(t["closed_deadline"])}</p>')
    else:
        sel = preselect if preselect in ("accepted", "tentative", "declined") else (
            v["status"] if v["status"] in ("accepted", "tentative", "declined") else
            ("accepted" if v["status"] == "waitlist" else None))
        opts = "".join(
            f'<label class="opt"><input type="radio" name="status" value="{s}"{" checked" if sel == s else ""} required> {e(t[k])}</label>'
            for s, k in (("accepted", "accept"), ("tentative", "tentative"), ("declined", "decline")))
        form = [f'<h2>{e(t["page_title"])}</h2><form method="post" action="{e(path)}">',
                f'<input type="hidden" name="lang" value="{e(lang)}">',
                f"<fieldset><legend>{e(t['q_status'])}</legend>{opts}</fieldset>"]
        if v["allow_plus_ones"]:
            o_ = "".join(f'<option value="{n}"{" selected" if n == v["plus_ones"] else ""}>{n}</option>'
                         for n in range(0, v["allow_plus_ones"] + 1))
            form.append(f'<p><label for="plus">{e(t["q_plus"])}</label><select id="plus" name="plus_ones">{o_}</select></p>')
        form.append(f'<p><label for="comment">{e(t["q_comment"])}</label>'
                    f'<textarea id="comment" name="comment" maxlength="500">{e(v["comment"] or "")}</textarea></p>')
        form.append(f'<button type="submit">{e(t["submit"])}</button></form>')
        if v["rsvp_deadline"]:
            dl = fmt_point(v["deadline_local"], v["timezone"], lang)
            form.append(f'<p class="small">{e(t["deadline_info"].format(d=dl))}</p>')
        parts.append("".join(form))
    parts.append(f'<p class="small"><a href="{e(path)}/event.ics">{e(t["ics"])}</a></p>')
    return _html_page(o, lang, v["title"], "".join(parts), status=status, path=path)


def _form(raw: bytes) -> dict:
    if len(raw) > 8192:
        raise Fail(413, "too_large")
    try:
        q = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=10)
    except ValueError:
        return {}
    return {k: v[0] for k, v in q.items() if v}


@router.get("/e/{org_id}/{tok}", include_in_schema=False)
def rsvp_page(req: Request, org_id: str, tok: str):
    """Nur anzeigen. ?r=accepted|tentative|declined wählt die Antwort vor, gespeichert wird erst per POST."""
    LIMIT.check(f"evpub:{_ip(req)}", 60, 300)
    o, v = _public(org_id, tok)
    if not v:
        return _invalid(req)
    lang = _pick_lang(req, req.query_params.get("lang"), v["contact_locale"], o)
    return _rsvp_page(req, o, v, lang, req.url.path, preselect=req.query_params.get("r"))


@router.post("/e/{org_id}/{tok}", include_in_schema=False)
def rsvp_post(req: Request, org_id: str, tok: str, raw: bytes = Depends(raw_body)):
    LIMIT.check(f"evpub:{_ip(req)}", 30, 300)
    form = _form(raw)
    o, v = _public(org_id, tok)
    if not v:
        return _invalid(req)
    lang = _pick_lang(req, form.get("lang"), v["contact_locale"], o)
    t = T[lang]
    st = form.get("status", "")
    try:
        plus = int(form.get("plus_ones") or 0)
    except ValueError:
        plus = -1
    comment = (form.get("comment") or "").replace("\r\n", "\n").strip()
    if st not in ("accepted", "tentative", "declined") or not 0 <= plus <= v["allow_plus_ones"] or len(comment) > 500:
        return _rsvp_page(req, o, v, lang, req.url.path, notice=t["invalid"], notice_warn=True, status=422)
    with db.tenant(org_id) as cur:
        cur.execute("SELECT ccm.event_rsvp_set(%s,%s,%s,%s,%s,%s) AS r",
                    (org_id, rsvp_token_hash(tok), st, plus, comment or None, _ip(req)))
        r = cur.fetchone()["r"]
        cur.execute("SELECT * FROM ccm.event_rsvp_view(%s,%s)", (org_id, rsvp_token_hash(tok)))
        v = cur.fetchone()
    res = r.get("result")
    if res == "not_found" or not v:
        return _invalid(req)
    if res in ("closed", "deadline_passed"):
        return _rsvp_page(req, o, v, lang, req.url.path, status=409)
    if r.get("status") == "waitlist":
        return _rsvp_page(req, o, v, lang, req.url.path, notice=t["waitlist"], notice_warn=True)
    return _rsvp_page(req, o, v, lang, req.url.path, notice=t["saved"] if res == "changed" else t["unchanged"])


@router.get("/e/{org_id}/{tok}/event.ics", include_in_schema=False)
def rsvp_ics(req: Request, org_id: str, tok: str):
    LIMIT.check(f"evpub:{_ip(req)}", 60, 300)
    o, v = _public(org_id, tok)
    if not v:
        return _invalid(req)
    ev = {"event_id": v["event_id"], "title": v["title"], "description_html": v["description_html"], "starts_at": v["starts_at"],
          "ends_at": v["ends_at"], "location": v["location"], "online_url": v["online_url"], "timezone": v["timezone"],
          "status": v["event_status"], "version": v["version"]}
    return Response(event_ics(ev, o), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{ics_filename(v["title"])}"'})
