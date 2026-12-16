"""Strang Organisation: Einstellungen (Branding, Sprache, Zeitzone, Impressum), Rollenmatrix, Einladungen über Ryh Identity,
Mitgliederverwaltung, Tarif/Kontingente/Monatsverbrauch, Änderungsanträge an den Betreiber, Datenexport, Sitzungen.
Vertrag: api/fragments/org.yaml. Mandant nur aus der Sitzung; Systemvorgänge über SECURITY DEFINER-Funktionen (040_org.sql)."""
from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import Depends, APIRouter, Request, Response
from fastapi.responses import JSONResponse

from . import db, sysmail, zitadel_users
from .app import raw_body, COOKIE, PUBLIC_URL, SESSION_TTL, LIMIT, Fail, audit, body_json, client_ip, ctx, need
from .security import ip_prefix, new_token, token_hash

router = APIRouter()

PENDING_COOKIE = "__Host-ccm-pending"        # ausstehende Identität (gesetzt von /auth/callback, siehe docs/patches/app-invite.patch)
ROLES = ("owner", "admin", "sender", "viewer")
LOCALES = ("en", "de", "vi")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_SID = re.compile(r"^[0-9a-f]{32}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_EMAIL = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")
_PHONE = re.compile(r"^\+?[0-9][0-9 ()./-]{4,38}[0-9]$")
_URL = re.compile(r"^https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(/[^\s<>\"]*)?$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Fehlercodes dieses Strangs, die db.STATUS nicht kennt
CODES = {"last_owner": 409, "invite_exists": 409, "invite_not_open": 409, "request_exists": 409, "request_closed": 409,
         "invalid": 422, "conflict": 409, "unauthenticated": 401}
# Ergebnis der Einladungsprüfung -> HTTP-Status
INVITE_STATUS = {"invite_invalid": 410, "invite_used": 410, "invite_expired": 410, "invite_email_unverified": 403,
                 "invite_email_mismatch": 403, "invite_org_mismatch": 403, "limit_reached": 429, "account_disabled": 403,
                 "unauthenticated": 401, "no_membership": 403}


@contextmanager
def _tx(org: str | None = None):
    try:
        with (db.tenant(org) if org else db.system()) as cur:
            yield cur
    except Fail as e:
        if e.code in CODES and e.status == 400:
            raise Fail(CODES[e.code], e.code, e.details) from None
        raise


def _invite_links(tok: str) -> dict:
    return {"invite_url": f"{PUBLIC_URL}/auth/login?invite={tok}", "landing_url": f"{PUBLIC_URL}/invite/{tok}"}


def system_delivery(org_id: str, email: str, role: str, tok: str, lang: str | None, idem: str) -> dict:
    """Konto in der eigenen Anmeldung anlegen (falls nötig) und Einladung über die System-Absenderdomain senden.
    Außerhalb der Transaktion; Fehler machen die Einladung nicht ungültig (Link steht weiter in der Antwort)."""
    with db.tenant(org_id) as cur:                      # RLS: nur die eigene Organisation
        cur.execute("SELECT display_name, name, default_locale FROM ccm.orgs WHERE org_id = %s", (org_id,))
        o = cur.fetchone() or {}
    lng = sysmail.pick_lang(lang, o.get("default_locale"))
    account, _ = zitadel_users.ensure_account(email, lng)
    mail = sysmail.send_invitation(email, lng, o.get("display_name") or o.get("name") or org_id, role,
                                   _invite_links(tok)["invite_url"], idem)
    return {"mail": mail, "account": account, "language": lng}


def _logo(org_id: str, has_logo: bool) -> str | None:
    return f"{PUBLIC_URL}/brand/{org_id}/logo.png" if has_logo else None


def _text(d: dict, key: str, maxlen: int, errs: dict, multiline: bool = False, required: bool = False) -> str | None:
    v = d.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs[key] = "required"
        return None
    if not isinstance(v, str):
        errs[key] = "invalid"
        return None
    v = v.strip()
    if len(v) > maxlen or _CTRL.search(v) or (not multiline and ("\r" in v or "\n" in v)):
        errs[key] = "invalid"
    return v


# =====================================================================================================
# Einladungen: öffentlich (Landeseite) und Annahme mit ausstehender Identität
# =====================================================================================================
@router.get("/api/invitations/{token}")
def invitation_info(req: Request, token: str):
    LIMIT.check(f"invite:{ip_prefix(client_ip(req))}", 60, 300)
    if not _TOKEN.match(token):
        raise Fail(404, "not_found")
    with _tx() as cur:
        cur.execute("SELECT * FROM ccm.invite_info(%s)", (token_hash(token),))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return {"org": {"display_name": r["org_display_name"], "logo_url": _logo(r["org_id"], r["has_logo"]),
                    "primary_color": r["primary_color"], "default_locale": r["default_locale"]},
            "role": r["role"], "state": r["state"], "expired": r["state"] == "expired", "expires_at": r["expires_at"],
            "email_hint": r["email_hint"], "login_url": f"/auth/login?invite={token}",
            "pending_identity": bool(req.cookies.get(PENDING_COOKIE))}


@router.post("/api/invitations/{token}/accept")
def invitation_accept(req: Request, token: str):
    LIMIT.check(f"invite:{ip_prefix(client_ip(req))}", 60, 300)
    if not _TOKEN.match(token):
        raise Fail(404, "not_found")
    pend = req.cookies.get(PENDING_COOKIE)
    login = {"login_url": f"/auth/login?invite={token}"}
    if not pend:
        raise Fail(401, "unauthenticated", login)
    tok = new_token()
    with _tx() as cur:
        cur.execute("SELECT ccm.invite_accept_pending(%s,%s,%s,%s::interval,%s) AS r",
                    (token_hash(token), token_hash(pend), token_hash(tok), f"{SESSION_TTL} seconds", ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
    if "error" in r:
        code = r["error"]
        raise Fail(INVITE_STATUS.get(code, 400), code, login if code == "unauthenticated" else None)
    resp = JSONResponse({"ok": True, "org_id": r["org_id"], "role": r["role"]})
    resp.set_cookie(COOKIE, tok, max_age=SESSION_TTL, path="/", secure=True, httponly=True, samesite="strict")
    resp.delete_cookie(PENDING_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return resp


# =====================================================================================================
# Einstellungen
# =====================================================================================================
SETTINGS_COLS = ("org_id, name, display_name, status, sending_mode, marketing_enabled, primary_color, secondary_color, accent_color, default_locale, "
                 "timezone, footer_text, legal_name, legal_address, legal_email, legal_website, legal_register, legal_phone, country, plan_id, "
                 "(identity_org_id IS NOT NULL) AS identity_linked, (logo_png IS NOT NULL) AS has_logo")


def _settings(cur, org_id: str) -> dict:
    cur.execute(f"SELECT {SETTINGS_COLS} FROM ccm.orgs WHERE org_id = %s", (org_id,))
    o = cur.fetchone()
    if not o:
        raise Fail(404, "not_found")
    o["logo_url"] = _logo(o["org_id"], o.pop("has_logo"))
    o["locales"] = list(LOCALES)
    return o


@router.get("/api/org/settings")
def settings_get(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        return _settings(cur, c["org_id"])


@router.patch("/api/org/settings")
def settings_patch(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw)
    sets, errs = {}, {}
    if "display_name" in d:
        v = _text(d, "display_name", 80, errs, required=True)
        sets["display_name"] = v
    for k in ("primary_color", "secondary_color", "accent_color"):
        if k in d:
            v = d[k]
            if v is None and k in ("secondary_color", "accent_color"):
                sets[k] = None
            elif not isinstance(v, str) or not _COLOR.match(v):
                errs[k] = "invalid"
            else:
                sets[k] = v
    if "default_locale" in d:
        if d["default_locale"] not in LOCALES:
            errs["default_locale"] = "invalid"
        sets["default_locale"] = d["default_locale"]
    if "footer_text" in d:
        sets["footer_text"] = _text(d, "footer_text", 1000, errs, multiline=True)
    for k, n, ml in (("legal_name", 200, False), ("legal_address", 500, True), ("legal_register", 200, False)):
        if k in d:
            sets[k] = _text(d, k, n, errs, multiline=ml)
    if "legal_email" in d:
        v = _text(d, "legal_email", 254, errs)
        v = v.lower() if v else None
        if v and not _EMAIL.match(v):
            errs["legal_email"] = "invalid"
        sets["legal_email"] = v
    if "legal_website" in d:
        v = _text(d, "legal_website", 200, errs)
        if v and not _URL.match(v):
            errs["legal_website"] = "invalid"
        sets["legal_website"] = v
    if "legal_phone" in d:                           # Strang Härtung (200), Rechtsvorgabe T5
        v = _text(d, "legal_phone", 40, errs)
        if v and not _PHONE.match(v):
            errs["legal_phone"] = "invalid"
        sets["legal_phone"] = v
    if "country" in d:                               # ab 2.13.0: Sitzland (ISO 3166-1 alpha-2), z. B. VN
        v = d["country"]
        if v is not None and (not isinstance(v, str) or not re.fullmatch(r"[A-Za-z]{2}", v)):
            errs["country"] = "invalid"
        else:
            sets["country"] = v.upper() if v else None
    with _tx(c["org_id"]) as cur:
        if "timezone" in d:
            tz = d["timezone"]
            ok = isinstance(tz, str) and 0 < len(tz) <= 64 and "/" in tz or tz == "UTC"
            if ok:
                cur.execute("SELECT 1 AS ok FROM pg_catalog.pg_timezone_names WHERE name = %s", (tz,))
                ok = cur.fetchone() is not None
            if not ok:
                errs["timezone"] = "invalid"
            sets["timezone"] = tz
        if errs:
            raise Fail(422, "invalid", {"fields": errs})
        if sets:
            cur.execute(f"UPDATE ccm.orgs SET {', '.join(f'{k} = %s' for k in sets)} WHERE org_id = %s",
                        list(sets.values()) + [c["org_id"]])
            audit(cur, c, "org.settings", "org", c["org_id"], {"fields": sorted(sets)}, req)
        return _settings(cur, c["org_id"])


@router.get("/api/org/roles")
def roles_matrix(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT role, permission FROM ccm.role_permissions ORDER BY role, permission")
        rows = cur.fetchall()
    perms = sorted({r["permission"] for r in rows})
    by_role = {r: [x["permission"] for x in rows if x["role"] == r] for r in ROLES}
    return {"items": [{"role": r, "permissions": by_role[r]} for r in ROLES], "permissions": perms, "my_role": c["role"]}


# =====================================================================================================
# Einladungen verwalten (Recht org.members; Regeln owner/admin in der DB)
# =====================================================================================================
INV_COLS = ("invitation_id, email_norm AS email, role, CASE WHEN status = 'pending' AND expires_at <= now() THEN 'expired' "
            "ELSE status END AS status, created_by, created_by_label, created_at, expires_at, accepted_at, revoked_at")


@router.get("/api/org/invitations")
def invitations_list(req: Request, status: str = ""):
    c = ctx(req)
    need(c, "org.members")
    if status and status not in ("pending", "accepted", "revoked", "expired"):
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    with _tx(c["org_id"]) as cur:
        cur.execute(f"SELECT * FROM (SELECT {INV_COLS} FROM ccm.invitations) i WHERE (%s = '' OR status = %s) "
                    "ORDER BY created_at DESC LIMIT 200", (status, status))
        return {"items": cur.fetchall(), "next_cursor": None}


def _invitation(cur, inv_id) -> dict:
    cur.execute(f"SELECT {INV_COLS} FROM ccm.invitations WHERE invitation_id = %s", (inv_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.post("/api/org/invitations", status_code=201)
def invitations_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.members")
    LIMIT.check(f"invite-create:{c['user_id']}", 50, 3600)
    d = body_json(raw, 4000)
    email, role = d.get("email"), d.get("role")
    errs = {}
    if not isinstance(email, str) or not _EMAIL.match(email.strip().lower()) or len(email) > 254:
        errs["email"] = "invalid"
    if role not in ROLES:
        errs["role"] = "invalid"
    lang = d.get("language")
    if lang is not None and lang not in sysmail.LANGS:
        errs["language"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    tok = new_token()
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.invite_create(%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], email, role, token_hash(tok)))
        r = cur.fetchone()["r"]
        audit(cur, c, "invite.created", "invitation", r["invitation_id"], {"role": role}, req)
        out = _invitation(cur, r["invitation_id"])
    # Zustellung: Link wird weiterhin angezeigt (share_link); zusätzlich Systemversand, sofern eingerichtet (2.10.0)
    sd = system_delivery(c["org_id"], out["email"], role, tok, lang, f"invite-{r['invitation_id']}-{token_hash(tok)[:8].hex()}")
    with _tx(c["org_id"]) as cur:
        audit(cur, c, "invite.system_delivery", "invitation", str(r["invitation_id"]), sd, req)
    return {**out, **_invite_links(tok), "delivery": "share_link", "system_delivery": sd}


@router.post("/api/org/invitations/{invitation_id}/renew")
def invitations_renew(req: Request, invitation_id: uuid.UUID):
    c = ctx(req)
    need(c, "org.members")
    tok = new_token()
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.invite_renew(%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], invitation_id, token_hash(tok)))
        cur.fetchone()
        audit(cur, c, "invite.renewed", "invitation", str(invitation_id), None, req)
        out = _invitation(cur, invitation_id)
    sd = system_delivery(c["org_id"], out["email"], out["role"], tok, None, f"invite-{invitation_id}-{token_hash(tok)[:8].hex()}")
    with _tx(c["org_id"]) as cur:
        audit(cur, c, "invite.system_delivery", "invitation", str(invitation_id), sd, req)
    return {**out, **_invite_links(tok), "delivery": "share_link", "system_delivery": sd}


@router.delete("/api/org/invitations/{invitation_id}", status_code=204)
def invitations_revoke(req: Request, invitation_id: uuid.UUID):
    c = ctx(req)
    need(c, "org.members")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.invite_revoke(%s,%s,%s)", (c["org_id"], c["user_id"], invitation_id))
        audit(cur, c, "invite.revoked", "invitation", str(invitation_id), None, req)
    return Response(status_code=204)


# =====================================================================================================
# Mitglieder (Recht org.members; owner/admin- und Letzter-owner-Regeln in der DB)
# =====================================================================================================
def _member(cur, org_id: str, user_id, me) -> dict:
    cur.execute("SELECT * FROM ccm.org_members(%s) WHERE user_id = %s", (org_id, user_id))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return dict(r, is_me=str(r["user_id"]) == str(me))


@router.patch("/api/org/members/{user_id}")
def members_patch(req: Request, user_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.members")
    d = body_json(raw, 2000)
    role, status = d.get("role"), d.get("status")
    errs = {}
    if role is not None and role not in ROLES:
        errs["role"] = "invalid"
    if status is not None and status not in ("active", "disabled"):
        errs["status"] = "invalid"
    if role is None and status is None:
        errs["role"] = "required"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.member_change(%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], user_id, role, status))
        r = cur.fetchone()["r"]
        audit(cur, c, "member.updated", "user", str(user_id), r, req)
        return _member(cur, c["org_id"], user_id, c["user_id"])


@router.delete("/api/org/members/{user_id}", status_code=204)
def members_remove(req: Request, user_id: uuid.UUID):
    c = ctx(req)
    need(c, "org.members")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.member_remove(%s,%s,%s) AS r", (c["org_id"], c["user_id"], user_id))
        audit(cur, c, "member.removed", "user", str(user_id), cur.fetchone()["r"], req)
    return Response(status_code=204)


@router.post("/api/org/members/{user_id}/sessions/revoke")
def members_revoke_sessions(req: Request, user_id: uuid.UUID):
    c = ctx(req)
    need(c, "org.members")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.member_revoke_sessions(%s,%s,%s) AS n", (c["org_id"], c["user_id"], user_id))
        n = cur.fetchone()["n"]
        audit(cur, c, "member.sessions_revoked", "user", str(user_id), {"count": n}, req)
    return {"revoked": n}


# =====================================================================================================
# Tarif, Kontingente, Monatsverbrauch
# =====================================================================================================
QUOTA_KINDS = ("members", "contacts", "storage_bytes", "emails_month")


@router.get("/api/org/plan")
def plan_get(req: Request):
    c = ctx(req)
    need(c, "usage.read")
    with _tx(c["org_id"]) as cur:
        cur.execute("""SELECT p.plan_id, p.name, p.monthly_cap, p.max_members, p.max_contacts, p.storage_bytes, p.features,
                              p.included_quotas
                         FROM ccm.orgs o JOIN ccm.plans p USING (plan_id) WHERE o.org_id = %s""", (c["org_id"],))
        plan = cur.fetchone()
        quotas = {}
        for k in QUOTA_KINDS:
            cur.execute("SELECT ccm.quota_check(%s,%s,0) AS q", (c["org_id"], k))
            q = cur.fetchone()["q"]
            quotas[k] = {"limit": q["limit"], "used": q["used"]}
        cur.execute("SELECT request_id, payload->>'plan_id' AS plan_id, requested_at FROM ccm.change_requests "
                    "WHERE kind = 'plan_change' AND status = 'pending'")
        pending = cur.fetchone()
        cur.execute("SELECT ccm.org_plan_price(%s) AS p", (c["org_id"],))     # nur ausdrücklich freigegebene Preise (198)
        price = cur.fetchone()["p"]
    return {"plan": plan, "quotas": quotas, "pending_plan_change": pending, "price": price}


def _monthly(cur, months: int) -> list[dict]:
    cur.execute("""SELECT to_char(date_trunc('month', at AT TIME ZONE 'UTC'), 'YYYY-MM') AS period,
                          coalesce(sum(quantity) FILTER (WHERE kind = 'email_sent'), 0)::bigint AS emails_sent,
                          coalesce(sum(quantity) FILTER (WHERE kind = 'email_received'), 0)::bigint AS emails_received,
                          coalesce(sum(quantity) FILTER (WHERE kind IN ('email_reserved','email_released')), 0)::bigint AS emails_reserved
                     FROM ccm.usage_ledger
                    WHERE at >= (date_trunc('month', now() AT TIME ZONE 'UTC') - make_interval(months => %s)) AT TIME ZONE 'UTC'
                    GROUP BY 1""", (months - 1,))
    rows = {r["period"]: r for r in cur.fetchall()}
    cur.execute("SELECT to_char(period, 'YYYY-MM') AS period, status FROM ccm.billing_events WHERE kind = 'emails_sent'")
    bill = {r["period"]: r["status"] for r in cur.fetchall()}
    now = datetime.now(timezone.utc)
    out = []
    for i in range(months):
        y, m = divmod(now.year * 12 + now.month - 1 - i, 12)
        p = f"{y:04d}-{m + 1:02d}"
        r = rows.get(p) or {"emails_sent": 0, "emails_received": 0, "emails_reserved": 0}
        out.append({"period": p, "emails_sent": r["emails_sent"], "emails_received": r["emails_received"],
                    "emails_reserved": r["emails_reserved"], "closed": i > 0, "billing_status": bill.get(p)})
    return out


@router.get("/api/org/usage/monthly")
def usage_monthly(req: Request, months: int = 12):
    c = ctx(req)
    need(c, "usage.read")
    months = max(1, min(int(months), 24))
    with _tx(c["org_id"]) as cur:
        return {"items": _monthly(cur, months), "next_cursor": None}


# =====================================================================================================
# Änderungsanträge (Absender, Tarif) und Löschantrag
# =====================================================================================================
CR_COLS = "request_id, kind, payload, status, requested_by, requested_at, decided_at, decision_note"


@router.get("/api/org/change-requests")
def change_requests_list(req: Request):
    c = ctx(req)
    need(c, "org.settings")
    with _tx(c["org_id"]) as cur:
        cur.execute(f"SELECT {CR_COLS} FROM ccm.change_requests ORDER BY requested_at DESC LIMIT 100")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/org/change-requests", status_code=201)
def change_requests_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw, 4000)
    kind, p = d.get("kind"), d.get("payload") or {}
    errs: dict = {}
    if kind not in ("sender_change", "plan_change") or not isinstance(p, dict):
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    payload: dict = {}
    if kind == "sender_change":
        if "from_name" in p:
            v = _text(p, "from_name", 80, errs, required=True)
            if v and any(ch in v for ch in '<>"'):
                errs["from_name"] = "invalid"
            payload["from_name"] = v
        if "reply_to" in p:
            v = (p.get("reply_to") or "").strip().lower()
            if v and (len(v) > 254 or not _EMAIL.match(v)):
                errs["reply_to"] = "invalid"
            payload["reply_to"] = v
        if not payload and not errs:
            errs["payload"] = "required"
        note = _text(p, "note", 500, errs, multiline=True)
        if note:
            payload["note"] = note
    else:
        if not isinstance(p.get("plan_id"), str):
            errs["plan_id"] = "required"
        payload["plan_id"] = p.get("plan_id")
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.change_request_create(%s,%s,%s,%s) AS id", (c["org_id"], c["user_id"], kind, json.dumps(payload)))
        rid = cur.fetchone()["id"]
        audit(cur, c, "change_request.created", "change_request", str(rid), {"kind": kind}, req)   # keine Inhalte/Adressen
        cur.execute(f"SELECT {CR_COLS} FROM ccm.change_requests WHERE request_id = %s", (rid,))
        return cur.fetchone()


@router.delete("/api/org/change-requests/{request_id}", status_code=204)
def change_requests_cancel(req: Request, request_id: uuid.UUID):
    c = ctx(req)
    need(c, "org.settings")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.change_request_cancel(%s,%s,%s)", (c["org_id"], c["user_id"], request_id))
        audit(cur, c, "change_request.cancelled", "change_request", str(request_id), None, req)
    return Response(status_code=204)


@router.post("/api/org/deletion-request", status_code=201)
def deletion_request(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.delete")
    d = body_json(raw, 4000)
    errs: dict = {}
    if d.get("confirm_org_id") != c["org_id"]:
        errs["confirm_org_id"] = "mismatch"
    reason = _text(d, "reason", 500, errs, multiline=True)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.change_request_create(%s,%s,'org_deletion',%s) AS id",
                    (c["org_id"], c["user_id"], json.dumps({"reason": reason} if reason else {})))
        rid = cur.fetchone()["id"]
        audit(cur, c, "org.deletion_requested", "change_request", str(rid), None, req)
        cur.execute(f"SELECT {CR_COLS} FROM ccm.change_requests WHERE request_id = %s", (rid,))
        return cur.fetchone()


# =====================================================================================================
# Datenexport (nur owner)
# =====================================================================================================
@router.get("/api/org/export")
def org_export(req: Request):
    c = ctx(req)
    need(c, "org.export")
    LIMIT.check(f"export:{c['org_id']}", 10, 3600)
    with _tx(c["org_id"]) as cur:
        settings = _settings(cur, c["org_id"])
        cur.execute("""SELECT max_conversation_recipients, max_individual_recipients, owner_review_threshold, contract_daily_cap,
                              per_user_hourly_sends, max_attachment_bytes, warmup_stage FROM ccm.org_limits""")
        limits = cur.fetchone()
        cur.execute("SELECT from_name, from_email, reply_to, domain, domain_status, is_default FROM ccm.sender_identities")
        senders = cur.fetchall()
        cur.execute("SELECT * FROM ccm.org_members(%s)", (c["org_id"],))
        members = cur.fetchall()
        cur.execute(f"SELECT {INV_COLS} FROM ccm.invitations ORDER BY created_at")
        invitations = cur.fetchall()
        cur.execute("SELECT count(*) AS n FROM ccm.contacts")
        contacts = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM ccm.contact_groups")
        groups = cur.fetchone()["n"]
        usage = _monthly(cur, 24)
        cur.execute(f"SELECT {CR_COLS} FROM ccm.change_requests ORDER BY requested_at")
        crs = cur.fetchall()
        audit(cur, c, "org.export", "org", c["org_id"], None, req)
    data = {"format": "ryhcc-mail.org-export.v1", "generated_at": datetime.now(timezone.utc), "org": settings, "limits": limits,
            "senders": senders, "members": members, "invitations": invitations,
            "counts": {"contacts": contacts, "contact_groups": groups}, "usage_monthly": usage, "change_requests": crs}
    body = json.dumps(data, default=str, ensure_ascii=False, indent=1).encode()
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="ryhcc-mail-{c["org_id"]}-export.json"'})


# =====================================================================================================
# Eigene Sitzungen
# =====================================================================================================
def _cur_hash(req: Request) -> bytes:
    return token_hash(req.cookies.get(COOKIE) or "")


@router.get("/api/me/sessions")
def my_sessions(req: Request):
    ctx(req)
    with _tx() as cur:
        cur.execute("SELECT * FROM ccm.my_sessions(%s)", (_cur_hash(req),))
        return {"items": cur.fetchall(), "next_cursor": None}


@router.delete("/api/me/sessions/{session_id}", status_code=204)
def my_session_revoke(req: Request, session_id: str):
    c = ctx(req)
    if not _SID.match(session_id):
        raise Fail(404, "not_found")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.my_sessions_revoke(%s,%s) AS n", (_cur_hash(req), session_id))
        if cur.fetchone()["n"] == 0:
            raise Fail(404, "not_found")
        audit(cur, c, "session.revoked", "user", str(c["user_id"]), {"count": 1}, req)
    return Response(status_code=204)


@router.post("/api/me/sessions/revoke-others")
def my_sessions_revoke_others(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.my_sessions_revoke(%s,NULL) AS n", (_cur_hash(req),))
        n = cur.fetchone()["n"]
        audit(cur, c, "session.revoked", "user", str(c["user_id"]), {"count": n}, req)
    return {"revoked": n}
