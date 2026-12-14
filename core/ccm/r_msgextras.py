"""Strang Nachrichten-Extras (Org-Mail über Resend). Vertrag: api/fragments/msgextras.yaml.

Versandart wechseln, Nachrichtenoptionen (Priorität, geplanter Versand, Absenderidentität), Vertretung, Senden rückgängig
(Rückruf), geplante Nachrichten, EML-Export, Einladungen (ICS), Kontaktnotizen und Kontaktverlauf.
Regeln wie in app.py: Mandant nur aus der Sitzung, Daten nur in db.tenant() (RLS); alles, was Versandzustand, Identitäten
oder Vertretungen ändert, läuft über SECURITY DEFINER-Funktionen aus core/sql/180_msgextras.sql (Rechte erneut im
Datenbankkern). Ins Protokoll nur IDs, Zahlen und Schalter."""
from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request, Response

from . import content as C
from . import db
from . import eml as E
from .app import (ATT_COLS, LIMIT, Fail, _inbox_on, _load_msg, _logo_url, _msg_out, _org_row, addr_list, audit, body_json,
                  client_ip, ctx, dec_cursor, enc_cursor, lim, need, raw_body)
from .security import ip_prefix
from .w_msgextras import INVITE_CTYPE, invite_ics

router = APIRouter()

UNDO_CHOICES = (0, 5, 10, 20, 30)
UNDO_DEFAULT = 10
PRIORITIES = ("low", "normal", "high")
MIN_SCHEDULE_SECONDS, MAX_SCHEDULE_DAYS = 60, 30
NOTE_MAX = 5000
MAX_NOTES = 500
# Codes aus SQL, die db.STATUS nicht kennt (dort 400)
EXTRA_STATUS = {"invalid": 422, "not_a_draft": 409, "not_queued": 409, "too_late": 409, "conflict": 409}
_PH_ANY = re.compile(r"\{\{\s*([a-z_]+|custom\.[a-z][a-z0-9_]{1,39})\s*\}\}")
_TZ = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}")


@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _ip(req: Request):
    return ip_prefix(client_ip(req))


def _uuid(v, field: str) -> str | None:
    if v is None or v == "":
        return None
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _when(v, field: str) -> datetime:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None
    if t.tzinfo is None:
        raise Fail(422, "invalid", {"fields": {field: "timezone_required"}})
    return t.astimezone(timezone.utc)


def _send_at(v) -> datetime | None:
    if v is None or v == "":
        return None
    t = _when(v, "send_at")
    now = datetime.now(timezone.utc)
    if t < now + timedelta(seconds=MIN_SCHEDULE_SECONDS) or t > now + timedelta(days=MAX_SCHEDULE_DAYS):
        raise Fail(422, "invalid", {"fields": {"send_at": "out_of_range"}, "max_days": MAX_SCHEDULE_DAYS})
    return t


def _identities(cur, c: dict) -> list[dict]:
    cur.execute("SELECT * FROM ccm.msgx_identities(%s,%s)", (c["org_id"], c["user_id"]))
    return cur.fetchall()


def _identity_out(r: dict | None) -> dict | None:
    if not r:
        return None
    return {"id": r["identity_id"], "email": r["email"], "display_name": r["display_name"], "mode": r["mode"],
            "kind": r["kind"], "is_default": r["is_default"]}


# =====================================================================================================
# 1  Versandart eines Entwurfs wechseln
# =====================================================================================================
@router.patch("/api/messages/{message_id}/mode")
def msg_mode(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """conversation <-> individual. „group“ ist ein Alias für conversation (eine Mail an alle)."""
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw, 10_000)
    mode = {"group": "conversation"}.get(d.get("mode"), d.get("mode"))
    errs = {}
    if mode not in ("conversation", "individual"):
        errs["mode"] = "invalid"
    if not isinstance(d.get("version"), int) or isinstance(d.get("version"), bool):
        errs["version"] = "required"
    ph = d.get("placeholders", "keep")
    if ph not in ("keep", "remove"):
        errs["placeholders"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    if mode == "individual":
        need(c, "messages.send_individual")
    with _tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id, lock=True)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        if m["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        info = {"from": m["mode"], "to": mode, "recipients": 0, "dropped_addresses": 0, "review_required": True,
                "placeholders_inactive": []}
        if m["mode"] == mode:
            return {**_msg_out(cur, m), "mode_change": {**info, "review_required": False}}
        subject, body = None, None
        if mode == "individual":
            # Adressen -> Kontakte (über contact_id oder Adresse). Adressen ohne Kontakt entfallen (Einzelversand braucht Kontakt
            # mit Beziehung); keine automatische Kontaktanlage.
            addrs = list(m["to_addrs"]) + list(m["cc_addrs"]) + list(m["bcc_addrs"])
            norms = sorted({str(a.get("email", "")).strip().lower() for a in addrs if a.get("email")})
            ids = sorted({str(a["contact_id"]) for a in addrs if a.get("contact_id")})
            cur.execute("""SELECT contact_id, email_norm FROM ccm.contacts WHERE contact_id = ANY(%s::uuid[]) OR email_norm = ANY(%s)""",
                        (ids, norms))
            found = cur.fetchall()
            known = {r["email_norm"] for r in found}
            contact_ids = sorted({str(r["contact_id"]) for r in found})
            info["dropped_addresses"] = len([n for n in norms if n not in known])
            info["recipients"] = len(contact_ids)
            to = cc = bcc = []
            tags: list[str] = []
        else:
            # Kontakte/Tags -> Bcc (niemand sieht die anderen Empfänger). Personalisierung entfällt: Platzhalter werden in
            # Unterhaltungen nicht ersetzt (bleiben als Text oder werden auf Wunsch entfernt).
            cur.execute("SELECT max_conversation_recipients AS n FROM ccm.org_limits")
            cap = cur.fetchone()["n"]
            cur.execute("""SELECT contact_id, email, first_name, last_name FROM ccm.contacts
                            WHERE contact_id = ANY(%s::uuid[]) OR tags && %s ORDER BY email_norm LIMIT %s""",
                        ([str(x) for x in m["recipient_contact_ids"]], list(m["recipient_tags"]), cap + 1))
            rows = cur.fetchall()
            if len(rows) > cap:
                raise Fail(422, "invalid", {"fields": {"mode": "too_many_recipients"}, "max": cap})
            bcc = [{"email": r["email"].strip(),
                    "name": " ".join(x for x in (r["first_name"], r["last_name"]) if x).replace("\r", " ").replace("\n", " ")[:120] or None,
                    "contact_id": str(r["contact_id"])} for r in rows if C.valid_email(r["email"].strip())]
            info["dropped_addresses"] = len(rows) - len(bcc)
            bcc = addr_list(bcc, "bcc") if bcc else []
            to, cc, contact_ids, tags = [], [], [], []
            info["recipients"] = len(bcc)
            used = sorted(p for p in C.placeholders_used(m["subject"], m["body_html"]) if C.is_placeholder(p))
            if ph == "remove" and used:
                subject = " ".join(_PH_ANY.sub("", m["subject"]).split())[:250]
                body = C.clean_html(_PH_ANY.sub("", m["body_html"]))
            else:
                info["placeholders_inactive"] = used
        cur.execute("SELECT ccm.msgx_set_mode(%s,%s,%s,%s,%s,%s,%s,%s,%s::uuid[],%s,%s,%s) AS v",
                    (c["org_id"], c["user_id"], message_id, d["version"], mode, json.dumps(to), json.dumps(cc), json.dumps(bcc),
                     contact_ids, tags, subject, body))
        cur.fetchone()
        _invite_refresh(cur, c, message_id)
        audit(cur, c, "message.mode_changed", "message", str(message_id),
              {"from": m["mode"], "to": mode, "recipients": info["recipients"], "dropped": info["dropped_addresses"]}, req)
        return {**_msg_out(cur, _load_msg(cur, message_id)), "mode_change": info}


# =====================================================================================================
# 2  Nachrichtenoptionen
# =====================================================================================================
def _options(cur, c: dict, message_id) -> dict:
    m = _load_msg(cur, message_id)
    cur.execute("SELECT priority, send_at, identity_id, undo_until FROM ccm.message_options WHERE message_id = %s", (message_id,))
    o = cur.fetchone() or {"priority": "normal", "send_at": None, "identity_id": None, "undo_until": None}
    ident = None
    if o["identity_id"]:
        ident = next((i for i in _identities(cur, c) if str(i["identity_id"]) == str(o["identity_id"])), None)
        ident = _identity_out(ident) or {"id": o["identity_id"], "email": None, "display_name": None, "mode": None,
                                          "kind": None, "is_default": False, "available": False}
    cur.execute("""SELECT max(not_before) AS t FROM ccm.send_jobs WHERE message_id = %s AND status = 'queued' AND not_before > now()""",
                (message_id,))
    pending = cur.fetchone()["t"]
    undo = o["undo_until"] if o["undo_until"] and o["undo_until"] > datetime.now(timezone.utc) and m["state"] == "queued" else None
    return {"message_id": m["message_id"], "version": m["version"], "state": m["state"], "priority": o["priority"],
            "send_at": o["send_at"], "identity_id": o["identity_id"], "identity": ident, "undo_until": undo,
            "scheduled_for": pending if m["state"] == "queued" and not undo else None}


@router.get("/api/messages/{message_id}/options")
def options_get(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with _tenant(c["org_id"]) as cur:
        return _options(cur, c, message_id)


def _options_write(req: Request, message_id: uuid.UUID, raw: bytes):
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw, 5_000)
    sets: dict = {}
    if "priority" in d:
        if d["priority"] not in PRIORITIES:
            raise Fail(422, "invalid", {"fields": {"priority": "invalid"}})
        sets["priority"] = d["priority"]
    if "send_at" in d:
        sets["send_at"] = _send_at(d["send_at"])
    if "identity_id" in d:
        sets["identity_id"] = _uuid(d["identity_id"], "identity_id")
    if "version" in d and (not isinstance(d["version"], int) or isinstance(d["version"], bool)):
        raise Fail(422, "invalid", {"fields": {"version": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id, lock=True)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        if "version" in d and d["version"] != m["version"]:
            raise Fail(409, "version_conflict")
        if sets.get("identity_id"):
            if not any(str(i["identity_id"]) == sets["identity_id"] for i in _identities(cur, c)):
                raise Fail(403, "forbidden", {"code": "identity_not_allowed"})
        if sets:
            cols = ", ".join(sets)
            ph = ", ".join(["%s"] * len(sets))
            upd = ", ".join(f"{k} = EXCLUDED.{k}" for k in sets)
            cur.execute(f"""INSERT INTO ccm.message_options(message_id, org_id, updated_by, {cols}) VALUES (%s,%s,%s,{ph})
                            ON CONFLICT (message_id) DO UPDATE SET {upd}, updated_by = EXCLUDED.updated_by, updated_at = now()""",
                        [message_id, c["org_id"], c["user_id"], *sets.values()])
            # Bestätigung beim Senden bezieht sich auf die Version: geänderte Optionen verlangen eine neue Prüfung
            cur.execute("UPDATE ccm.messages SET version = version + 1, updated_at = now() WHERE message_id = %s", (message_id,))
            audit(cur, c, "message.options", "message", str(message_id),
                  {"fields": sorted(sets), "priority": sets.get("priority"), "scheduled": sets.get("send_at") is not None
                   if "send_at" in sets else None}, req)
        return _options(cur, c, message_id)


@router.put("/api/messages/{message_id}/options")
def options_put(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    return _options_write(req, message_id, raw)


@router.patch("/api/messages/{message_id}/options")
def options_patch(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    return _options_write(req, message_id, raw)


# =====================================================================================================
# 4/5  Senden rückgängig, Richtlinie, geplante Nachrichten
# =====================================================================================================
@router.get("/api/sending/policy")
def policy_get(req: Request):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT undo_seconds, updated_at FROM ccm.sending_policies")
        r = cur.fetchone()
    return {"undo_seconds": r["undo_seconds"] if r else UNDO_DEFAULT, "choices": list(UNDO_CHOICES),
            "updated_at": r["updated_at"] if r else None}


@router.put("/api/sending/policy")
def policy_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw, 1_000)
    v = d.get("undo_seconds")
    if not isinstance(v, int) or isinstance(v, bool) or v not in UNDO_CHOICES:
        raise Fail(422, "invalid", {"fields": {"undo_seconds": "invalid"}, "choices": list(UNDO_CHOICES)})
    with _tenant(c["org_id"]) as cur:
        cur.execute("""INSERT INTO ccm.sending_policies(org_id, undo_seconds, updated_by) VALUES (%s,%s,%s)
                       ON CONFLICT (org_id) DO UPDATE SET undo_seconds = EXCLUDED.undo_seconds, updated_by = EXCLUDED.updated_by,
                                                          updated_at = now()""", (c["org_id"], v, c["user_id"]))
        audit(cur, c, "sending.policy", "org", c["org_id"], {"undo_seconds": v}, req)
    return policy_get(req)


@router.post("/api/messages/{message_id}/recall")
def msg_recall(req: Request, message_id: uuid.UUID):
    """Zurück zum Entwurf, solange kein Versandjob vergeben ist; sonst 409 too_late."""
    c = ctx(req)
    need(c, "messages.send")
    with _tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        cur.execute("SELECT ccm.msgx_recall(%s,%s,%s,false,%s) AS r", (c["org_id"], c["user_id"], message_id, _ip(req)))
        r = cur.fetchone()["r"]
        return {**_msg_out(cur, _load_msg(cur, message_id)), "recall": r}


@router.get("/api/sending/scheduled")
def scheduled_list(req: Request, limit: int = 50, cursor: str | None = None):
    """Geplante, noch nicht fällige reguläre Nachrichten (ohne Nachrichten, die nur in der Rückrufzeit warten)."""
    c = ctx(req)
    need(c, "messages.read")
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT * FROM (
                          SELECT m.message_id, m.subject, m.mode, m.queued_by, m.queued_at, max(j.not_before) AS scheduled_at,
                                 (SELECT count(*) FROM ccm.message_recipients r WHERE r.message_id = m.message_id
                                     AND r.status = 'queued') AS recipients
                            FROM ccm.messages m JOIN ccm.send_jobs j ON j.message_id = m.message_id
                            LEFT JOIN ccm.message_options o ON o.message_id = m.message_id
                           WHERE m.state = 'queued' AND m.mailbox_folder = 'main' AND j.status = 'queued' AND j.not_before > now()
                             AND (o.undo_until IS NULL OR j.not_before > o.undo_until)
                           GROUP BY m.message_id) x
                        {'WHERE (x.scheduled_at, x.message_id) > (%s, %s::uuid)' if cur_ else ''}
                        ORDER BY x.scheduled_at, x.message_id LIMIT %s""", (list(cur_) if cur_ else []) + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    items = [{"id": r["message_id"], "name": r["subject"], "subject": r["subject"], "mode": r["mode"],
              "scheduled_at": r["scheduled_at"], "recipients": r["recipients"], "queued_at": r["queued_at"],
              "mine": str(r["queued_by"]) == str(c["user_id"])} for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["scheduled_at"], rows[-1]["message_id"]) if more else None}


@router.delete("/api/sending/scheduled/{message_id}")
def scheduled_cancel(req: Request, message_id: uuid.UUID):
    """Planung aufheben: Nachricht wird wieder Entwurf (Termin in den Optionen gelöscht), Reservierung frei."""
    c = ctx(req)
    need(c, "messages.send")
    with _tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        cur.execute("SELECT ccm.msgx_recall(%s,%s,%s,true,%s) AS r", (c["org_id"], c["user_id"], message_id, _ip(req)))
        r = cur.fetchone()["r"]
        return {**_msg_out(cur, _load_msg(cur, message_id)), "recall": r}


# =====================================================================================================
# 3  Vertretung
# =====================================================================================================
@router.get("/api/delegations")
def delegations_list(req: Request):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.msgx_delegations(%s,%s)", (c["org_id"], c["user_id"]))
        rows = cur.fetchall()
    items = [{"id": r["delegation_id"], "user_id": r["delegate_id"], "display_name": r["delegate_name"], "mode": r["mode"],
              "scope": r["scope"], "sender_id": r["sender_id"], "identity_email": r["identity_email"],
              "grantor_id": r["grantor_id"], "grantor_name": r["grantor_name"], "created_at": r["created_at"],
              "direction": "granted" if str(r["grantor_id"]) == str(c["user_id"]) else
                           ("received" if str(r["delegate_id"]) == str(c["user_id"]) else "other")} for r in rows]
    return {"items": items, "next_cursor": None}


@router.get("/api/delegations/identities")
def delegations_identities(req: Request):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        rows = _identities(cur, c)
    current = next((r["identity_id"] for r in rows if r["is_default"] and r["kind"] == "org"), None)
    return {"current": current, "items": [_identity_out(r) for r in rows]}


@router.get("/api/delegations/candidates")
def delegations_candidates(req: Request):
    c = ctx(req)
    need(c, "messages.send")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.msgx_delegate_candidates(%s,%s)", (c["org_id"], c["user_id"]))
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/delegations", status_code=201)
def delegations_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 2_000)
    delegate = _uuid(d.get("user_id"), "user_id")
    sender = _uuid(d.get("sender_id"), "sender_id")
    if not delegate:
        raise Fail(422, "invalid", {"fields": {"user_id": "required"}})
    if d.get("mode") not in ("read", "send_as", "on_behalf"):
        raise Fail(422, "invalid", {"fields": {"mode": "invalid"}})
    LIMIT.check(f"delegation:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.msgx_delegation_create(%s,%s,%s,%s,%s,%s) AS id",
                    (c["org_id"], c["user_id"], delegate, d["mode"], sender, _ip(req)))
        did = cur.fetchone()["id"]
    return next(x for x in delegations_list(req)["items"] if str(x["id"]) == str(did))


@router.delete("/api/delegations/{delegation_id}", status_code=204)
def delegations_delete(req: Request, delegation_id: uuid.UUID):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.msgx_delegation_delete(%s,%s,%s,%s)", (c["org_id"], c["user_id"], delegation_id, _ip(req)))
    return Response(status_code=204)


# =====================================================================================================
# 6  EML-Export
# =====================================================================================================
def _eml_response(data: bytes, subject: str | None) -> Response:
    fn = E.safe_filename(subject)
    return Response(data, media_type="message/rfc822",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"',
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def _out_eml(cur, c: dict, message_id) -> tuple[bytes, str]:
    cur.execute("SELECT * FROM ccm.messages WHERE message_id = %s AND mailbox_folder <> 'deleted'", (message_id,))
    m = cur.fetchone()
    if not m:
        raise Fail(404, "not_found")
    o = _org_row(cur, c["org_id"])
    cur.execute("""SELECT sender_id, from_name, from_email, reply_to, domain FROM ccm.sender_identities
                    WHERE sender_id = %s OR (%s::uuid IS NULL AND is_default) ORDER BY is_default LIMIT 1""",
                (m["sender_id"], m["sender_id"]))
    s = cur.fetchone()
    cur.execute("SELECT priority, identity_id FROM ccm.message_options WHERE message_id = %s", (message_id,))
    opt = cur.fetchone() or {}
    frm = (s["from_name"], s["from_email"]) if s else None
    extra = {"X-RyhCC-Export": "outbound", "X-RyhCC-State": m["state"], "X-RyhCC-Mode": m["mode"]}
    if opt.get("identity_id"):
        cur.execute("SELECT * FROM ccm.msgx_identities(%s,%s) WHERE identity_id = %s",
                    (c["org_id"], m["queued_by"] or m["created_by"], opt["identity_id"]))
        i = cur.fetchone()
        if i:
            frm = (i["display_name"], i["email"])
            extra["X-RyhCC-Identity-Mode"] = i["mode"]   # Sender-Kopfzeile (on_behalf) setzt nur der Versand
    domain = (s["domain"] if s else None) or "ryhcc.invalid"
    cur.execute("SELECT job_id FROM ccm.send_jobs WHERE message_id = %s AND kind = 'conversation' LIMIT 1", (message_id,))
    j = cur.fetchone()
    msgid = f"<ccm-{j['job_id']}@{domain}>" if j else f"<ccm-msg-{m['message_id']}@{domain}>"
    cur.execute("""SELECT a.filename, a.content_type, a.data FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
                    WHERE ma.message_id = %s AND a.scan_status = 'clean' ORDER BY ma.position""", (message_id,))
    atts = [(a["filename"], a["content_type"], bytes(a["data"])) for a in cur.fetchall()]
    if opt.get("priority") == "high":
        extra.update({"X-Priority": "1 (Highest)", "Importance": "High"})
    elif opt.get("priority") == "low":
        extra.update({"X-Priority": "5 (Lowest)", "Importance": "Low"})
    individual = m["mode"] == "individual"
    if individual:
        cur.execute("SELECT count(*) AS n FROM ccm.message_recipients WHERE message_id = %s AND status <> 'suppressed'", (message_id,))
        extra["X-RyhCC-Recipients"] = str(cur.fetchone()["n"])
    data = E.build(from_=frm, to=[] if individual else m["to_addrs"], cc=[] if individual else m["cc_addrs"],
                   bcc=[] if individual else m["bcc_addrs"], undisclosed=individual, subject=m["subject"],
                   date=m["queued_at"] or m["updated_at"], message_id=msgid, in_reply_to=m["in_reply_to"],
                   references=m["references_hdr"], reply_to=s["reply_to"] if s else None,
                   text=C.html_to_text(m["body_html"]) + C.text_footer(o), html=C.layout(o, m["body_html"], _logo_url(o)),
                   attachments=atts, extra_headers=extra)
    return data, m["subject"]


@router.get("/api/messages/{message_id}/eml")
def msg_eml(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    LIMIT.check(f"eml:{c['user_id']}", 120, 3600)
    with _tenant(c["org_id"]) as cur:
        data, subject = _out_eml(cur, c, message_id)
        audit(cur, c, "message.exported", "message", str(message_id), {"format": "eml"}, req)
    return _eml_response(data, subject)


@router.get("/api/conversations/{conversation_id}/messages/{item_id}/eml")
def conv_eml(req: Request, conversation_id: uuid.UUID, item_id: uuid.UUID):
    """Eingegangene Mail (inbound_id) oder ausgehende Nachricht (message_id) dieser Unterhaltung als EML.
    Eingehende Mails werden aus den gespeicherten Teilen rekonstruiert (Rohmail wird nicht gespeichert)."""
    c = ctx(req)
    need(c, "inbox.read")
    LIMIT.check(f"eml:{c['user_id']}", 120, 3600)
    with _tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute("""SELECT * FROM ccm.inbound_messages WHERE inbound_id = %s AND conversation_id = %s AND fetch_status = 'fetched'""",
                    (item_id, conversation_id))
        i = cur.fetchone()
        if not i:
            cur.execute("SELECT 1 FROM ccm.messages WHERE message_id = %s AND conversation_id = %s AND state <> 'draft'",
                        (item_id, conversation_id))
            if not cur.fetchone():
                raise Fail(404, "not_found")
            need(c, "messages.read")
            data, subject = _out_eml(cur, c, item_id)
            audit(cur, c, "message.exported", "message", str(item_id), {"format": "eml"}, req)
            return _eml_response(data, subject)
        cur.execute("""SELECT a.filename, a.content_type, a.data, a.scan_status FROM ccm.inbound_attachments ia
                        JOIN ccm.attachments a USING (attachment_id) WHERE ia.inbound_id = %s ORDER BY ia.position""", (item_id,))
        rows = cur.fetchall()
        atts = [(a["filename"], a["content_type"], bytes(a["data"])) for a in rows if a["scan_status"] == "clean"]
        extra = {"X-RyhCC-Export": "reconstructed"}
        if len(atts) < len(rows):
            extra["X-RyhCC-Omitted-Attachments"] = str(len(rows) - len(atts))
        if i["auth"]:
            extra["X-RyhCC-Auth"] = " ".join(f"{k}={v}" for k, v in sorted(i["auth"].items()) if k in ("spf", "dkim", "dmarc"))
        data = E.build(from_=(i["from_name"], i["from_email"]), to=i["to_addrs"], cc=i["cc_addrs"], subject=i["subject"],
                       date=i["received_at"], message_id=i["message_id_hdr"], in_reply_to=i["in_reply_to"],
                       references=i["references_hdr"], text=i["body_text"] or C.html_to_text(i["body_html"] or ""),
                       html=i["body_html"], attachments=atts, extra_headers=extra)
        audit(cur, c, "inbound.exported", "inbound", str(item_id), {"format": "eml"}, req)
    return _eml_response(data, i["subject"])


# =====================================================================================================
# 7  Einladungen (ICS)
# =====================================================================================================
def _organizer(cur, c: dict, message_id) -> tuple[str | None, str, str]:
    """Absender der Einladung: gewählte Identität (falls erlaubt), sonst Standardabsender. -> (Name, Adresse, Domain)"""
    cur.execute("SELECT identity_id FROM ccm.message_options WHERE message_id = %s", (message_id,))
    o = cur.fetchone()
    ids = _identities(cur, c)
    pick = None
    if o and o["identity_id"]:
        pick = next((i for i in ids if str(i["identity_id"]) == str(o["identity_id"])), None)
    if pick:
        return pick["display_name"], pick["email"], pick["email"].split("@", 1)[1]
    cur.execute("SELECT from_name, from_email, domain FROM ccm.sender_identities WHERE is_default")
    s = cur.fetchone()
    if not s:
        raise Fail(403, "sending_locked")
    return s["from_name"], s["from_email"], s["domain"]


def _invite_attendees(cur, m: dict) -> list[tuple[str | None, str]]:
    """Unterhaltung: An und Cc (nie Bcc). Einzelversand: keine (der Worker setzt je Job genau den Empfänger ein)."""
    if m["mode"] != "conversation":
        return []
    return [(a.get("name"), a["email"]) for a in list(m["to_addrs"]) + list(m["cc_addrs"]) if a.get("email")]


def _invite_store(cur, c: dict, message_id, meta: dict) -> dict:
    m = _load_msg(cur, message_id, lock=True)
    if m["state"] != "draft":
        raise Fail(409, "not_a_draft")
    name, email, domain = _organizer(cur, c, message_id)
    cur.execute("SELECT uid, sequence FROM ccm.message_invites WHERE message_id = %s", (message_id,))
    old = cur.fetchone()
    uid = old["uid"] if old else f"{uuid.uuid4()}@{domain}"
    data = invite_ics(uid=uid, title=meta["title"], starts_at=meta["starts_at"], ends_at=meta["ends_at"], organizer=(name, email),
                      attendees=_invite_attendees(cur, m), location=meta.get("location") or "",
                      description=meta.get("description") or "", tzid=meta.get("timezone"),
                      sequence=(old["sequence"] + 1) if old else 0)
    from .app import quota
    quota(cur, c["org_id"], "storage_bytes", len(data))
    cur.execute("SELECT ccm.msgx_invite_set(%s,%s,%s,%s,%s,%s) AS r",
                (c["org_id"], c["user_id"], message_id, data, uid,
                 json.dumps({**meta, "starts_at": meta["starts_at"].isoformat(), "ends_at": meta["ends_at"].isoformat()})))
    return cur.fetchone()["r"]


def _invite_refresh(cur, c: dict, message_id):
    """Nach Änderung der Versandart: Einladung mit neuer Teilnehmerliste (gleiche UID, SEQUENCE + 1)."""
    cur.execute("SELECT title, starts_at, ends_at, timezone, location, description FROM ccm.message_invites WHERE message_id = %s",
                (message_id,))
    meta = cur.fetchone()
    if meta:
        _invite_store(cur, c, message_id, dict(meta))


def _invite_out(cur, message_id) -> dict | None:
    cur.execute(f"""SELECT i.uid, i.sequence, i.title, i.starts_at, i.ends_at, i.timezone, i.location, i.description, i.updated_at,
                           a.{', a.'.join(ATT_COLS.split(', '))}
                      FROM ccm.message_invites i JOIN ccm.attachments a USING (attachment_id) WHERE i.message_id = %s""", (message_id,))
    r = cur.fetchone()
    if not r:
        return None
    att = {k: r[k] for k in ATT_COLS.split(", ")}
    return {"uid": r["uid"], "sequence": r["sequence"], "title": r["title"], "starts_at": r["starts_at"], "ends_at": r["ends_at"],
            "timezone": r["timezone"], "location": r["location"], "description": r["description"], "method": "REQUEST",
            "content_type": INVITE_CTYPE, "attachment": att, "updated_at": r["updated_at"]}


@router.get("/api/messages/{message_id}/invite")
def invite_get(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with _tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        r = _invite_out(cur, message_id)
    if not r:
        raise Fail(404, "not_found")
    return r


@router.post("/api/messages/{message_id}/invite")
def invite_set(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Erzeugt die Einladung serverseitig (ein vom Client gesendetes Feld `ics` wird ignoriert). Erneuter Aufruf ersetzt sie."""
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw, 20_000)
    errs: dict = {}
    title = d.get("title")
    if not isinstance(title, str) or not 1 <= len(" ".join(title.split())) <= 200:
        errs["title"] = "invalid"
    starts = ends = None
    try:
        starts = _when(d.get("starts_at"), "starts_at")
    except Fail as e:
        errs.update(e.details["fields"])
    try:
        ends = _when(d.get("ends_at"), "ends_at")
    except Fail as e:
        errs.update(e.details["fields"])
    if starts and ends and not (starts < ends <= starts + timedelta(days=31)):
        errs["ends_at"] = "out_of_range"
    loc, desc, tz = d.get("location"), d.get("description"), d.get("timezone")
    if loc is not None and (not isinstance(loc, str) or len(loc) > 300):
        errs["location"] = "invalid"
    if desc is not None and (not isinstance(desc, str) or len(desc) > 5000):
        errs["description"] = "invalid"
    if tz is not None and tz != "" and (not isinstance(tz, str) or len(tz) > 64 or not _TZ.fullmatch(tz)):
        errs["timezone"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    meta = {"title": " ".join(title.split()), "starts_at": starts, "ends_at": ends, "location": " ".join((loc or "").split()) or None,
            "description": (desc or "").strip() or None, "timezone": tz or None}
    LIMIT.check(f"invite:{c['user_id']}", 120, 3600)
    with _tenant(c["org_id"]) as cur:
        _invite_store(cur, c, message_id, meta)
        audit(cur, c, "message.invite", "message", str(message_id), None, req)
        return {**_msg_out(cur, _load_msg(cur, message_id)), "invite": _invite_out(cur, message_id)}


@router.delete("/api/messages/{message_id}/invite")
def invite_delete(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with _tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        cur.execute("SELECT ccm.msgx_invite_remove(%s,%s,%s) AS ok", (c["org_id"], c["user_id"], message_id))
        if not cur.fetchone()["ok"]:
            raise Fail(404, "not_found")
        return _msg_out(cur, _load_msg(cur, message_id))


# =====================================================================================================
# 8  Kontaktnotizen und Verlauf
# =====================================================================================================
def _contact_exists(cur, contact_id):
    cur.execute("SELECT contact_id, email_norm FROM ccm.contacts WHERE contact_id = %s", (contact_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _names(cur, org_id: str) -> dict:
    cur.execute("SELECT user_id, display_name FROM ccm.org_members(%s)", (org_id,))
    return {str(r["user_id"]): r["display_name"] for r in cur.fetchall()}


def _note_out(r: dict, names: dict, c: dict) -> dict:
    mine = str(r["author_user"]) == str(c["user_id"])
    return {"id": r["note_id"], "contact_id": r["contact_id"], "body": r["body"],
            "author": {"user_id": r["author_user"], "display_name": names.get(str(r["author_user"]))},
            "created_at": r["created_at"], "edited_at": r["edited_at"],
            "can_edit": mine and "contacts.write" in c["permissions"],
            "can_delete": (mine and "contacts.write" in c["permissions"]) or "contacts.delete" in c["permissions"]}


def _note_body(d: dict) -> str:
    b = d.get("body")
    if not isinstance(b, str) or not 1 <= len(b.strip()) <= NOTE_MAX or "\x00" in b:
        raise Fail(422, "invalid", {"fields": {"body": "invalid"}, "max": NOTE_MAX})
    return b.strip()


@router.get("/api/contacts/{contact_id}/notes")
def notes_list(req: Request, contact_id: uuid.UUID, limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with _tenant(c["org_id"]) as cur:
        _contact_exists(cur, contact_id)
        where, args = ["contact_id = %s"], [contact_id]
        if cur_:
            where.append("(created_at, note_id) < (%s, %s::uuid)")
            args += list(cur_)
        cur.execute(f"""SELECT * FROM ccm.contact_notes WHERE {' AND '.join(where)}
                        ORDER BY created_at DESC, note_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        names = _names(cur, c["org_id"])
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [_note_out(r, names, c) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["note_id"]) if more else None}


@router.post("/api/contacts/{contact_id}/notes", status_code=201)
def notes_create(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    body = _note_body(body_json(raw, 30_000))
    LIMIT.check(f"note:{c['user_id']}", 300, 3600)
    with _tenant(c["org_id"]) as cur:
        _contact_exists(cur, contact_id)
        cur.execute("SELECT count(*) AS n FROM ccm.contact_notes WHERE contact_id = %s", (contact_id,))
        if cur.fetchone()["n"] >= MAX_NOTES:
            raise Fail(429, "limit_reached", {"limit": "notes_per_contact", "max": MAX_NOTES})
        cur.execute("""INSERT INTO ccm.contact_notes(org_id, contact_id, author_user, body) VALUES (%s,%s,%s,%s) RETURNING *""",
                    (c["org_id"], contact_id, c["user_id"], body))
        r = cur.fetchone()
        audit(cur, c, "contact.note_added", "contact", str(contact_id), {"note": str(r["note_id"])}, req)
        return _note_out(r, _names(cur, c["org_id"]), c)


@router.patch("/api/contacts/{contact_id}/notes/{note_id}")
def notes_patch(req: Request, contact_id: uuid.UUID, note_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    body = _note_body(body_json(raw, 30_000))
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.contact_notes WHERE note_id = %s AND contact_id = %s FOR UPDATE", (note_id, contact_id))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        if str(r["author_user"]) != str(c["user_id"]):
            raise Fail(403, "forbidden")          # nur die Verfasserin/der Verfasser ändert den Wortlaut
        cur.execute("UPDATE ccm.contact_notes SET body = %s, edited_at = now() WHERE note_id = %s RETURNING *", (body, note_id))
        r = cur.fetchone()
        audit(cur, c, "contact.note_edited", "contact", str(contact_id), {"note": str(note_id)}, req)
        return _note_out(r, _names(cur, c["org_id"]), c)


@router.delete("/api/contacts/{contact_id}/notes/{note_id}", status_code=204)
def notes_delete(req: Request, contact_id: uuid.UUID, note_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.write")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT author_user FROM ccm.contact_notes WHERE note_id = %s AND contact_id = %s FOR UPDATE", (note_id, contact_id))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        if str(r["author_user"]) != str(c["user_id"]) and "contacts.delete" not in c["permissions"]:
            raise Fail(403, "forbidden")
        cur.execute("DELETE FROM ccm.contact_notes WHERE note_id = %s", (note_id,))
        audit(cur, c, "contact.note_deleted", "contact", str(contact_id), {"note": str(note_id)}, req)
    return Response(status_code=204)


@router.get("/api/contacts/{contact_id}/history")
def contact_history(req: Request, contact_id: uuid.UUID, limit: int = 50, cursor: str | None = None):
    """Kommunikationsverlauf ohne Inhalte: Nachrichten (aus/ein), Kampagnen, Veranstaltungen, Formulare, Einwilligungen.
    Jede Quelle nur mit ihrem Leserecht."""
    c = ctx(req)
    need(c, "contacts.read")
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    perms = set(c["permissions"])
    with _tenant(c["org_id"]) as cur:
        k = _contact_exists(cur, contact_id)
        p = {"cid": contact_id, "em": k["email_norm"]}
        parts = ["""SELECT k.consent_id AS id, 'consent'::text AS kind, NULL::text AS direction,
                           (k.status || ':' || k.method)::text AS subject, k.status::text AS status, k.at
                      FROM ccm.consents k WHERE k.contact_id = %(cid)s"""]
        if "messages.read" in perms:
            parts.append("""SELECT m.message_id, 'message', 'out', m.subject, max(mr.status), max(coalesce(j.sent_at, j.created_at))
                              FROM ccm.message_recipients mr JOIN ccm.messages m ON m.message_id = mr.message_id
                              JOIN ccm.send_jobs j ON j.job_id = mr.job_id
                             WHERE (mr.contact_id = %(cid)s OR mr.email_norm = %(em)s) AND m.mailbox_folder <> 'deleted'
                               AND mr.status <> 'cancelled' AND NOT j.is_test
                             GROUP BY m.message_id, m.subject""")
        cur.execute("SELECT inbox_enabled FROM ccm.orgs WHERE org_id = %s", (c["org_id"],))
        if "inbox.read" in perms and cur.fetchone()["inbox_enabled"]:
            parts.append("""SELECT i.inbound_id, 'message', 'in', i.subject, NULL, i.received_at FROM ccm.inbound_messages i
                             WHERE i.from_email = %(em)s AND i.fetch_status = 'fetched'""")
        if "campaigns.read" in perms:
            parts.append("""SELECT ca.campaign_id, 'campaign', 'out', ca.subject, max(j.status), max(coalesce(j.sent_at, j.created_at))
                              FROM ccm.send_jobs j JOIN ccm.campaigns ca ON ca.campaign_id = j.campaign_id
                             WHERE NOT j.is_test AND (j.contact_id = %(cid)s OR j.recipient_norm = %(em)s) AND j.status <> 'cancelled'
                             GROUP BY ca.campaign_id, ca.subject""")
        if "events.read" in perms:
            parts.append("""SELECT i.invitee_id, 'event', NULL, e.title, i.status, coalesce(i.responded_at, i.invited_at, i.created_at)
                              FROM ccm.event_invitees i JOIN ccm.events e ON e.event_id = i.event_id WHERE i.contact_id = %(cid)s""")
        if "automation.read" in perms:
            parts.append("""SELECT s.signup_id, 'form', 'in', coalesce(f.name, ''), s.status, s.created_at
                              FROM ccm.form_signups s LEFT JOIN ccm.signup_forms f ON f.form_id = s.form_id WHERE s.contact_id = %(cid)s""")
        where = ""
        if cur_:
            where = "WHERE (h.at, h.id) < (%(cat)s, %(cid2)s::uuid)"
            p.update({"cat": cur_[0], "cid2": cur_[1]})
        p["n"] = n + 1
        cur.execute("SELECT * FROM (" + " UNION ALL ".join(f"({x})" for x in parts) + f") h {where} "
                    "ORDER BY h.at DESC, h.id DESC LIMIT %(n)s", p)
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [{"id": r["id"], "kind": r["kind"], "direction": r["direction"], "subject": r["subject"],
                       "status": r["status"], "at": r["at"]} for r in rows],
            "next_cursor": enc_cursor(rows[-1]["at"], rows[-1]["id"]) if more else None}
