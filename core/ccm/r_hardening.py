"""Strang Härtung (Sicherheit und Mailfluss, Migration 200). Vertrag: api/fragments/hardening.yaml.

Betreiber (/api/admin/*, Prüfung wie r_admin._op: kein Betreiber 404, ohne MFA 403 mfa_required, schreiben nur operator_admin
mit Pflichtgrund; jede Handlung protokolliert in der Datenbank):
  Warteschlangen je Strom, Dead-Letter (Liste, erneut einreihen), Zustellstatistik, Zustellprotokoll je Nachricht (inhaltsfrei,
  Empfänger nur als Domain), Reputation und Marketingpausen, Versandsperren (kompromittierte Konten/Postfächer),
  Sicherheitsereignisse.
Mandant: Versandsperren/Marketingpause der eigenen Organisation (org.security), Sperre aufheben (nie die gesperrte Person),
  Zustellprotokoll eigener Nachrichten (messages.read), lokale Anmeldehistorie (Sitzung)."""
from __future__ import annotations

import re
from datetime import datetime
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request

from . import db, mailcow
from .app import COOKIE, Fail, audit, body_json, client_ip, ctx, dec_cursor, enc_cursor, need, raw_body
from .r_admin import _op, _tx
from .security import ip_prefix, token_hash

router = APIRouter()

STREAMS = ("transactional", "marketing", "system", "events", "webmail", "inbound")
STAT_STREAMS = ("transactional", "marketing")
GROUPS = ("day", "org", "domain", "stream")
_ORG = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_KIND = re.compile(r"^[a-z][a-z0-9_.]{1,59}$")
TENANT_CODES = {"invalid": 422, "conflict": 409}


def _ip(req: Request):
    return ip_prefix(client_ip(req))


def _call(sql: str, args: tuple):
    with _tx() as cur:
        cur.execute(sql, args)
        return cur.fetchone()["r"]


@contextmanager
def _ttx(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.code in TENANT_CODES and e.status == 400:
            raise Fail(TENANT_CODES[e.code], e.code, e.details) from None
        raise


def _limit(n: int | None, default: int = 50, maximum: int = 200) -> int:
    return max(1, min(int(n or default), maximum))


def _days(n: int | None, default: int, maximum: int, field: str = "days") -> int:
    if n is None:
        return default
    if n < 1 or n > maximum:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    return n


def _org_param(v: str, field: str = "org_id") -> str | None:
    if not v:
        return None
    if not _ORG.match(v):
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    return v


def _choice(v: str | None, allowed, field: str) -> str | None:
    if v in (None, ""):
        return None
    if v not in allowed:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    return v


def _reason(raw: bytes) -> tuple[dict, str]:
    d = body_json(raw, 20_000)
    r = d.get("reason")
    if not isinstance(r, str) or not r.strip():
        raise Fail(422, "invalid", {"fields": {"reason": "required"}})
    return d, r


def _uuid_field(d: dict, k: str) -> str | None:
    v = d.get(k)
    if v is None:
        return None
    try:
        return str(uuid.UUID(str(v)))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {k: "invalid"}}) from None


def _page(items: list, n: int, key) -> dict:
    more = len(items) > n
    items = items[:n]
    return {"items": items, "next_cursor": key(items[-1]) if more and items else None}


# =====================================================================================================
# Betreiber: Warteschlangen und Dead-Letter
# =====================================================================================================
@router.get("/api/admin/queues")
def admin_queues(req: Request):
    th, _ = _op(req)
    items = _call("SELECT ccm.hard_admin_queues(%s,%s) AS r", (th, _ip(req)))
    servers = [{"server": "resend", "kind": "provider", "status": "external",
                "detail": "Warteschlange beim Anbieter; eigene Ströme siehe items"},
               {"server": "mailserver", "kind": "mailcow", "status": "queue_not_monitored" if mailcow.configured() else "not_configured",
                "detail": None}]
    return {"items": items, "mail_servers": servers, "next_cursor": None}


@router.get("/api/admin/queues/dead-letter")
def admin_dead_letters(req: Request, stream: str = "transactional", org_id: str = "", limit: int = 50, cursor: str | None = None):
    th, _ = _op(req)
    st = _choice(stream, STREAMS, "stream") or "transactional"
    n = _limit(limit)
    cur_at, cur_id = dec_cursor(cursor) if cursor else (None, None)
    items = _call("SELECT ccm.hard_admin_dead_letters(%s,%s,%s,%s,%s,%s,%s) AS r",
                  (th, st, _org_param(org_id), cur_at, cur_id, n, _ip(req)))
    return _page(items, n, lambda x: enc_cursor(datetime.fromisoformat(x["created_at"]), x["id"]))


@router.post("/api/admin/queues/dead-letter/{stream}/{item_id}/requeue")
def admin_requeue(req: Request, stream: str, item_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    if stream not in STREAMS:
        raise Fail(404, "not_found")
    _, reason = _reason(raw)
    return _call("SELECT ccm.hard_admin_requeue(%s,%s,%s,%s,%s) AS r", (th, stream, item_id, reason, _ip(req)))


# =====================================================================================================
# Betreiber: Zustellung
# =====================================================================================================
@router.get("/api/admin/delivery/stats")
def admin_delivery_stats(req: Request, days: int | None = None, stream: str = "", org_id: str = "", group_by: str = "day"):
    th, _ = _op(req)
    return _call("SELECT ccm.hard_admin_delivery_stats(%s,%s,%s,%s,%s,%s) AS r",
                 (th, _days(days, 30, 90), _choice(stream, STAT_STREAMS, "stream"), _org_param(org_id),
                  _choice(group_by, GROUPS, "group_by") or "day", _ip(req)))


@router.get("/api/admin/delivery/messages/{message_id}")
def admin_delivery_log(req: Request, message_id: uuid.UUID):
    th, _ = _op(req)
    return _call("SELECT ccm.hard_admin_delivery_log(%s,%s,%s) AS r", (th, message_id, _ip(req)))


@router.get("/api/admin/reputation")
def admin_reputation(req: Request, org_id: str = ""):
    th, _ = _op(req)
    r = _call("SELECT ccm.hard_admin_reputation(%s,%s,%s) AS r", (th, _org_param(org_id), _ip(req)))
    return {**r, "next_cursor": None}


def _marketing(req: Request, org_id: str, action: str, raw: bytes) -> dict:
    th, _ = _op(req, write=True)
    if not _ORG.match(org_id):
        raise Fail(404, "not_found")
    _, reason = _reason(raw)
    return _call("SELECT ccm.hard_admin_marketing(%s,%s,%s,%s,%s) AS r", (th, org_id, action, reason, _ip(req)))


@router.post("/api/admin/reputation/{org_id}/marketing/pause")
def admin_marketing_pause(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _marketing(req, org_id, "pause", raw)


@router.post("/api/admin/reputation/{org_id}/marketing/release")
def admin_marketing_release(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _marketing(req, org_id, "release", raw)


# =====================================================================================================
# Betreiber: Versandsperren und Sicherheitsereignisse
# =====================================================================================================
@router.get("/api/admin/security/blocks")
def admin_blocks(req: Request, status: str = "active", org_id: str = ""):
    th, _ = _op(req)
    st = _choice(status, ("active", "all"), "status") or "active"
    items = _call("SELECT ccm.hard_admin_blocks(%s,%s,%s,%s) AS r", (th, st == "active", _org_param(org_id), _ip(req)))
    return {"items": items, "next_cursor": None}


@router.post("/api/admin/security/blocks", status_code=201)
def admin_block(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d, reason = _reason(raw)
    org = d.get("org_id")
    if not isinstance(org, str) or not _ORG.match(org):
        raise Fail(422, "invalid", {"fields": {"org_id": "invalid"}})
    return _call("SELECT ccm.hard_admin_block(%s,%s,%s,%s,%s,%s) AS r",
                 (th, org, _uuid_field(d, "user_id"), _uuid_field(d, "mailbox_id"), reason, _ip(req)))


@router.post("/api/admin/security/blocks/{block_id}/release")
def admin_block_release(req: Request, block_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    _, reason = _reason(raw)
    return _call("SELECT ccm.hard_admin_block_release(%s,%s,%s,%s) AS r", (th, block_id, reason, _ip(req)))


@router.get("/api/admin/security/events")
def admin_security_events(req: Request, days: int | None = None, kind: str = "", org_id: str = "", limit: int = 50,
                          cursor: str | None = None):
    th, _ = _op(req)
    if kind and not _KIND.match(kind):
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    if cursor is not None and not cursor.isdigit():
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}})
    n = _limit(limit)
    items = _call("SELECT ccm.hard_admin_security_events(%s,%s,%s,%s,%s,%s,%s) AS r",
                  (th, _days(days, 7, 400), kind or None, _org_param(org_id), int(cursor) if cursor else None, n, _ip(req)))
    return _page(items, n, lambda x: str(x["id"]))


# =====================================================================================================
# Mandant
# =====================================================================================================
@router.get("/api/org/security/sending")
def org_sending_security(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _ttx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.hard_org_security_state(%s) AS r", (c["org_id"],))
        return cur.fetchone()["r"]


@router.post("/api/org/security/blocks/{block_id}/release")
def org_block_release(req: Request, block_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.security")
    _, reason = _reason(raw)
    with _ttx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.hard_org_block_release(%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], block_id, reason, _ip(req)))
        return cur.fetchone()["r"]


@router.get("/api/messages/{message_id}/delivery-log")
def message_delivery_log(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with _ttx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.hard_message_delivery_log(%s,%s) AS r", (c["org_id"], message_id))
        return cur.fetchone()["r"]


@router.get("/api/me/login-history")
def my_login_history(req: Request, limit: int = 50):
    ctx(req)
    with db.system() as cur:
        cur.execute("SELECT ccm.hard_my_logins(%s,%s) AS r", (token_hash(req.cookies.get(COOKIE) or ""), max(1, min(int(limit or 50), 100))))
        return {"items": cur.fetchone()["r"], "next_cursor": None}



# =====================================================================================================
# Mandant: Marketing-Rechtsvorgaben (docs/legal/MARKETING-PRUEFUNG.md T2/T4/T5)
# =====================================================================================================
def _rules(cur, org_id: str) -> dict:
    cur.execute("SELECT ccm.marketing_rules(%s) AS r", (org_id,))
    return cur.fetchone()["r"]


@router.get("/api/org/marketing-rules")
def marketing_rules_get(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _ttx(c["org_id"]) as cur:
        return _rules(cur, c["org_id"])


@router.put("/api/org/marketing-rules")
def marketing_rules_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw)
    errs = {}
    mode = d.get("subject_prefix_mode", "auto")
    if mode not in ("auto", "on", "off"):
        errs["subject_prefix_mode"] = "invalid"
    pfx = d.get("subject_prefix", "[QC]")
    if pfx not in ("[QC]", "[AD]"):
        errs["subject_prefix"] = "invalid"
    lim = d.get("frequency_limit")
    if lim is not None and (isinstance(lim, bool) or not isinstance(lim, int) or not 0 <= lim <= 50):
        errs["frequency_limit"] = "invalid"
    unknown = set(d) - {"subject_prefix_mode", "subject_prefix", "frequency_limit"}
    for k in unknown:
        errs[k] = "unknown"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _ttx(c["org_id"]) as cur:
        cur.execute("""INSERT INTO ccm.org_marketing_rules(org_id, subject_prefix_mode, subject_prefix, frequency_limit, updated_by)
                       VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (org_id) DO UPDATE SET subject_prefix_mode = excluded.subject_prefix_mode,
                         subject_prefix = excluded.subject_prefix, frequency_limit = excluded.frequency_limit,
                         updated_at = now(), updated_by = excluded.updated_by""",
                    (c["org_id"], mode, pfx, lim, c["user_id"]))
        audit(cur, c, "org.marketing_rules", "org", c["org_id"],
              {"subject_prefix_mode": mode, "subject_prefix": pfx, "frequency_limit": lim}, req)
        return _rules(cur, c["org_id"])
