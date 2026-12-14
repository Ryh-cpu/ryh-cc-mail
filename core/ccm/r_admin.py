"""Strang Betreiber-Admin: Betreiberkonsole unter /api/admin/* (Übersichten über alle Organisationen, Betreiberaktionen mit
Pflichtgrund, Tarifverwaltung ohne Preise, Zustellqualität, technische Fehler, Missbrauchsschutz). Vertrag: api/fragments/admin.yaml.

Zugriff
  * Nur Betreiber (ccm.operators, angelegt über deploy/ops/operator.sh). Wer keiner ist – auch ohne Sitzung –, bekommt 404:
    der Bereich verrät seine Existenz nicht.
  * Sitzung mit MFA-Nachweis (ccm.sessions.mfa, gesetzt bei der Anmeldung, docs/patches/app-admin.patch), sonst 403 mfa_required.
    Nur für Tests: CCM_ADMIN_ALLOW_NO_MFA=1.
  * Schreiben nur operator_admin (403 forbidden).
  * Die API reicht nur den Hash des Sitzungstokens an die Datenbank; jede admin_*-Funktion (090_admin.sql) prüft den Betreiber
    selbst und protokolliert jede Handlung (auch Lesen). Mandantendaten liest ccm_app nie direkt mandantenübergreifend."""
from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request

from . import db
from .app import COOKIE, Fail, body_json, client_ip, raw_body
from .security import ip_prefix, token_hash

router = APIRouter()

# Fehlercodes dieses Strangs, die db.STATUS nicht kennt
CODES = {"invalid": 422, "conflict": 409, "org_ended": 409, "sender_unverified": 409, "request_closed": 409, "request_exists": 409}
_ORG = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_PLAN = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_FEATURE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_TOKEN = re.compile(r"^[a-z][a-z0-9_.-]{0,39}$")
ORG_STATUS = ("onboarding", "active", "paused", "ended")
MODES = ("locked", "internal_only", "live")
CHECK_VALUES = ("pass", "fail", "missing", "unknown")


@contextmanager
def _tx():
    try:
        with db.system() as cur:
            yield cur
    except Fail as e:
        if e.code in CODES and e.status == 400:
            raise Fail(CODES[e.code], e.code, e.details) from None
        raise


def _op(req: Request, write: bool = False) -> tuple[bytes, dict]:
    """Betreiber zur Sitzung. Kein Betreiber -> 404 (wie ein unbekannter Pfad)."""
    tok = req.cookies.get(COOKIE)
    if not tok:
        raise Fail(404, "not_found")
    th = token_hash(tok)
    with _tx() as cur:
        cur.execute("SELECT * FROM ccm.operator_resolve(%s)", (th,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    if not r["mfa"] and os.environ.get("CCM_ADMIN_ALLOW_NO_MFA") != "1":
        raise Fail(403, "mfa_required")
    if write and r["role"] != "operator_admin":
        raise Fail(403, "forbidden")
    return th, r


def _ip(req: Request):
    return ip_prefix(client_ip(req))


def _call(sql: str, args: tuple):
    with _tx() as cur:
        cur.execute(sql, args)
        return cur.fetchone()["r"]


def _org_id(org_id: str) -> str:
    if not _ORG.match(org_id):
        raise Fail(404, "not_found")
    return org_id


def _page(items: list, n: int, key) -> dict:
    more = len(items) > n
    items = items[:n]
    return {"items": items, "next_cursor": str(key(items[-1])) if more and items else None}


def _limit(n: int | None, default: int = 50, maximum: int = 200) -> int:
    return max(1, min(int(n or default), maximum))


def _bool(v: str | None, field: str) -> bool | None:
    if v in (None, ""):
        return None
    if v in ("true", "1"):
        return True
    if v in ("false", "0"):
        return False
    raise Fail(422, "invalid", {"fields": {field: "invalid"}})


def _choice(v: str | None, allowed, field: str) -> str | None:
    if v in (None, ""):
        return None
    if v not in allowed:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    return v


def _reason(d: dict) -> str:
    r = d.get("reason")
    if not isinstance(r, str) or not r.strip():
        raise Fail(422, "invalid", {"fields": {"reason": "required"}})
    return r


# =====================================================================================================
# Wer bin ich (Sichtbarkeit der Konsole in der Oberfläche)
# =====================================================================================================
@router.get("/api/admin/me")
def admin_me(req: Request):
    _, r = _op(req)
    return {"operator_id": r["operator_id"], "display_name": r["display_name"], "role": r["role"], "mfa": r["mfa"],
            "can_write": r["role"] == "operator_admin", "can_see_members": r["role"] in ("operator_admin", "operator_support")}


# =====================================================================================================
# Übersichten
# =====================================================================================================
@router.get("/api/admin/orgs")
def admin_orgs(req: Request, q: str = "", status: str = "", sending_mode: str = "", paused: str = "", plan_id: str = "",
               marketing: str = "", limit: int = 50, cursor: str | None = None):
    th, _ = _op(req)
    n = _limit(limit)
    pat = None
    if q:
        pat = "%" + q.strip()[:80].replace("\\", "").replace("%", "").replace("_", "\\_") + "%"
    if cursor is not None and not _ORG.match(cursor):
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}})
    if plan_id and not _PLAN.match(plan_id):
        raise Fail(422, "invalid", {"fields": {"plan_id": "invalid"}})
    items = _call("SELECT ccm.admin_orgs(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                  (th, pat, _choice(status, ORG_STATUS, "status"), _choice(sending_mode, MODES, "sending_mode"),
                   _bool(paused, "paused"), plan_id or None, _bool(marketing, "marketing"), cursor, n, _ip(req)))
    return _page(items, n, lambda x: x["org_id"])


@router.get("/api/admin/orgs/{org_id}")
def admin_org(req: Request, org_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_org(%s,%s,%s) AS r", (th, _org_id(org_id), _ip(req)))


@router.get("/api/admin/domains")
def admin_domains(req: Request, status: str = ""):
    th, _ = _op(req)
    items = _call("SELECT ccm.admin_domains(%s,%s,%s) AS r",
                  (th, _choice(status, ("verified", "pending", "failed"), "status"), _ip(req)))
    return {"items": items, "next_cursor": None}


@router.get("/api/admin/plans")
def admin_plans(req: Request):
    th, _ = _op(req)
    return {"items": _call("SELECT ccm.admin_plans(%s,%s) AS r", (th, _ip(req))), "next_cursor": None}


@router.get("/api/admin/plans/{plan_id}/history")
def admin_plan_history(req: Request, plan_id: str):
    th, _ = _op(req)
    if not _PLAN.match(plan_id):
        raise Fail(404, "not_found")
    return {"items": _call("SELECT ccm.admin_plan_history(%s,%s,%s) AS r", (th, plan_id, _ip(req))), "next_cursor": None}


@router.get("/api/admin/usage")
def admin_usage(req: Request, days: int = 30):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_usage(%s,%s,%s) AS r", (th, days, _ip(req)))


@router.get("/api/admin/quality")
def admin_quality(req: Request, days: int = 30):
    th, _ = _op(req)
    out = _call("SELECT ccm.admin_quality(%s,%s,%s) AS r", (th, days, _ip(req)))
    # Strang Härtung (200): Summen je Strom (transaktional/klassisch vs. Marketing) für denselben Zeitraum, additiv
    out["by_stream"] = _call("SELECT ccm.hard_admin_stream_totals(%s,%s) AS r", (th, out.get("days") or days))
    return out


@router.get("/api/admin/errors")
def admin_errors(req: Request, days: int = 7, level: str = "", component: str = "", org_id: str = "", limit: int = 50,
                 cursor: str | None = None):
    th, _ = _op(req)
    n = _limit(limit)
    if component and not _TOKEN.match(component):
        raise Fail(422, "invalid", {"fields": {"component": "invalid"}})
    if org_id and not _ORG.match(org_id):
        raise Fail(422, "invalid", {"fields": {"org_id": "invalid"}})
    if cursor is not None and not cursor.isdigit():
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}})
    r = _call("SELECT ccm.admin_errors(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
              (th, days, _choice(level, ("info", "warn", "error"), "level"), component or None, org_id or None,
               int(cursor) if cursor else None, n, _ip(req)))
    out = _page(r["items"], n, lambda x: x["id"])
    out["summary"] = r["summary"]
    return out


@router.get("/api/admin/abuse")
def admin_abuse(req: Request):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_abuse(%s,%s) AS r", (th, _ip(req)))


@router.get("/api/admin/change-requests")
def admin_change_requests(req: Request, status: str = "pending"):
    th, _ = _op(req)
    st = None if status == "all" else _choice(status, ("pending", "applied", "rejected", "cancelled"), "status")
    return {"items": _call("SELECT ccm.admin_change_requests(%s,%s,%s) AS r", (th, st, _ip(req))), "next_cursor": None}


@router.get("/api/admin/audit")
def admin_audit(req: Request, org_id: str = "", views: bool = False, limit: int = 50, cursor: str | None = None):
    th, _ = _op(req)
    n = _limit(limit)
    if org_id and not _ORG.match(org_id):
        raise Fail(422, "invalid", {"fields": {"org_id": "invalid"}})
    if cursor is not None and not cursor.isdigit():
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}})
    items = _call("SELECT ccm.admin_audit(%s,%s,%s,%s,%s,%s) AS r",
                  (th, org_id or None, int(cursor) if cursor else None, n, views, _ip(req)))
    return _page(items, n, lambda x: x["id"])


# =====================================================================================================
# Aktionen je Organisation (operator_admin, Pflichtgrund)
# =====================================================================================================
def _action(req: Request, org_id: str, action: str, raw: bytes, params) -> dict:
    th, _ = _op(req, write=True)
    org_id = _org_id(org_id)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    p = params(d)
    return _call("SELECT ccm.admin_org_action(%s,%s,%s,%s::jsonb,%s,%s) AS r", (th, org_id, action, json.dumps(p), reason, _ip(req)))


def _pick(*keys: str):
    return lambda d: {k: d[k] for k in keys if k in d}


@router.post("/api/admin/orgs/{org_id}/pause")
def admin_pause(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "pause", raw, _pick())


@router.post("/api/admin/orgs/{org_id}/resume")
def admin_resume(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "resume", raw, _pick())


@router.post("/api/admin/orgs/{org_id}/sending-mode")
def admin_sending_mode(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "sending_mode", raw, _pick("mode", "approved_by", "confirm"))


@router.post("/api/admin/orgs/{org_id}/warmup")
def admin_warmup(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "warmup_stage", raw, _pick("stage"))


@router.post("/api/admin/orgs/{org_id}/plan")
def admin_assign_plan(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "plan", raw, _pick("plan_id"))


LIMIT_KEYS = ("contract_daily_cap", "monthly_cap_override", "max_conversation_recipients", "max_individual_recipients",
              "owner_review_threshold", "per_user_hourly_sends", "max_attachment_bytes", "automation_hourly_sends",
              "event_hourly_sends")


@router.patch("/api/admin/orgs/{org_id}/limits")
def admin_limits(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    def params(d: dict) -> dict:
        lim = d.get("limits")
        if not isinstance(lim, dict) or not lim:
            raise Fail(422, "invalid", {"fields": {"limits": "required"}})
        bad = {k: "invalid" for k, v in lim.items()
               if k not in LIMIT_KEYS or not (v is None or (isinstance(v, int) and not isinstance(v, bool) and v >= 0))}
        if bad:
            raise Fail(422, "invalid", {"fields": bad})
        return lim
    return _action(req, org_id, "limits", raw, params)


@router.post("/api/admin/orgs/{org_id}/marketing")
def admin_marketing(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "marketing", raw, _pick("enabled", "approved_by", "confirm"))


@router.put("/api/admin/orgs/{org_id}/features/{feature}")
def admin_feature(req: Request, org_id: str, feature: str, raw: bytes = Depends(raw_body)):
    if not _FEATURE.match(feature):
        raise Fail(422, "invalid", {"fields": {"feature": "invalid"}})

    def params(d: dict) -> dict:
        if "enabled" not in d or d["enabled"] not in (True, False, None):
            raise Fail(422, "invalid", {"fields": {"enabled": "invalid"}})
        return {"feature": feature, "enabled": d["enabled"]}
    return _action(req, org_id, "feature", raw, params)


@router.post("/api/admin/orgs/{org_id}/revoke-sessions")
def admin_revoke_sessions(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _action(req, org_id, "revoke_sessions", raw, _pick("confirm"))


# =====================================================================================================
# Domains, Änderungsanträge, Tarife
# =====================================================================================================
@router.post("/api/admin/domains/{sender_id}/verify")
def admin_domain_verify(req: Request, sender_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d = body_json(raw, 20_000)
    return _call("SELECT ccm.admin_domain_verify(%s,%s,%s,%s) AS r", (th, sender_id, _reason(d), _ip(req)))


@router.post("/api/admin/domains/{sender_id}/checks", status_code=201)
def admin_domain_check(req: Request, sender_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d = body_json(raw, 20_000)
    errs = {k: "invalid" for k in ("spf", "dkim", "dmarc") if d.get(k) not in CHECK_VALUES}
    if d.get("source", "manual") not in ("manual", "ops", "provider"):
        errs["source"] = "invalid"
    note = d.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        errs["note"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return _call("SELECT ccm.admin_domain_check(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                 (th, sender_id, d["spf"], d["dkim"], d["dmarc"], d.get("source", "manual"), note, _ip(req)))


@router.post("/api/admin/change-requests/{request_id}/decide")
def admin_change_request_decide(req: Request, request_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d = body_json(raw, 20_000)
    if d.get("decision") not in ("apply", "reject"):
        raise Fail(422, "invalid", {"fields": {"decision": "invalid"}})
    confirm = d.get("confirm") if isinstance(d.get("confirm"), str) else None
    return _call("SELECT ccm.admin_change_request_decide(%s,%s,%s,%s,%s,%s) AS r",
                 (th, request_id, d["decision"], _reason(d), confirm, _ip(req)))


PLAN_KEYS = ("name", "active", "monthly_cap", "daily_cap", "max_members", "max_contacts", "storage_bytes", "features", "price_ref",
             "included_quotas")


@router.put("/api/admin/plans/{plan_id}")
def admin_plan_put(req: Request, plan_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    if not _PLAN.match(plan_id):
        raise Fail(422, "invalid", {"fields": {"plan_id": "invalid"}})
    d = body_json(raw, 20_000)
    reason = _reason(d)
    plan = d.get("plan")
    if not isinstance(plan, dict):
        raise Fail(422, "invalid", {"fields": {"plan": "required"}})
    bad = {k: "unknown" for k in plan if k not in PLAN_KEYS}
    if bad:
        raise Fail(422, "invalid", {"fields": bad})
    return _call("SELECT ccm.admin_plan_put(%s,%s,%s::jsonb,%s,%s) AS r", (th, plan_id, json.dumps(plan), reason, _ip(req)))
