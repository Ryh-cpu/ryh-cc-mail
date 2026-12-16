"""Strang SaaS-Organisationsebene: Funktionsübersicht (Tarif vs. Schranken), geschlossene Registrierung, Onboarding, eigene
Rollen, Sicherheits- und Aufbewahrungsrichtlinien, Rechnungen und Zusatzpakete, Support, Systemmeldungen und Betreiber-Übersichten
(unter /api/admin/*). Vertrag: api/fragments/saas.yaml, Grundsätze: docs/SAAS.md, Migration: core/sql/170_saas.sql.

Grundregel: Tarif-Features (ccm.org_feature) sagen nur „im Tarif enthalten“. Ob eine Funktion wirklich nutzbar ist, entscheiden
zusätzlich die Schranken (Versandmodus, Marketing-Freigabe, KI-Betreiberschalter/Schlüssel/Inhaber-Freigabe, Tracking-Opt-in mit
Rechtsgrundlage, Mail-Infrastruktur). GET /api/features erklärt beides; nichts hier lockert eine Schranke."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request, Response

from . import ai as AI
from . import db, mailcow
from .app import (COOKIE, LIMIT, PUBLIC_URL, SESSION_TTL, Fail, audit, body_json, client_ip, ctx, need, raw_body)
from .security import ip_prefix, new_token, token_hash

router = APIRouter()

# Fehlercodes dieses Strangs, die db.STATUS nicht kennt (SQL liefert sie als 400)
CODES = {"invalid": 422, "conflict": 409, "role_in_use": 409, "system_role_immutable": 409, "request_exists": 409,
         "request_closed": 409, "addon_active": 409, "slug_taken": 409, "signup_invalid": 410, "legal_hold": 409,
         "rate_limited": 429, "unauthenticated": 401}

SYSTEM_ROLES = ("owner", "admin", "sender", "viewer")
LOCALES = ("en", "de", "vi")
SIGNUP_KINDS = ("business", "freelancer", "organisation", "clubs", "networks")
MIGRATION_PROVIDERS = ("zoho", "google", "microsoft", "imap")
STEPS = ("profile", "branding", "sender", "domain", "team", "contacts", "migration", "consent_texts", "test_mail")
STEP_STATES = ("open", "done", "skipped")
PERSONAL_STEPS = ("name", "signature")          # je Person (2.11.0)
SIGNUP_MIN_SECONDS = 3            # Mindestzeit zwischen Formularabruf und Absenden (Bot-Schutz ohne Captcha)
SIGNUP_FORM_MAX_AGE = 7200
INVOICE_LINK_SECONDS = 300

_EMAIL = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")
_DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}[a-z0-9]$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_CTX_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_RANDOM_KEY = secrets.token_bytes(32)


@contextmanager
def _tx(org: str | None = None):
    try:
        with (db.tenant(org) if org else db.system()) as cur:
            yield cur
    except Fail as e:
        if e.code in CODES and e.status == 400:
            raise Fail(CODES[e.code], e.code, e.details) from None
        raise


def _key(purpose: str) -> bytes:
    """Ableitung aus CCM_SECRET_KEY (ohne Schlüssel: zufällig je Prozess – Links/Formulare gelten dann nur in diesem Prozess)."""
    base = os.environ.get("CCM_SECRET_KEY", "").encode() or _RANDOM_KEY
    return hmac.new(base, f"ccm-saas:{purpose}".encode(), hashlib.sha256).digest()


def _mac(purpose: str, msg: str) -> str:
    return hmac.new(_key(purpose), msg.encode(), hashlib.sha256).hexdigest()[:40]


def _text(d: dict, key: str, maxlen: int, errs: dict, *, required: bool = False, multiline: bool = False, minlen: int = 1,
          field: str | None = None) -> str | None:
    f = field or key
    v = d.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs[f] = "required"
        return None
    if not isinstance(v, str):
        errs[f] = "invalid"
        return None
    v = v.strip()
    if len(v) > maxlen or len(v) < minlen or _CTRL.search(v) or (not multiline and ("\r" in v or "\n" in v)):
        errs[f] = "invalid"
    return v


def _int(d: dict, key: str, lo: int, hi: int, errs: dict, nullable: bool = False):
    v = d.get(key)
    if v is None and nullable:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        errs[key] = "invalid"
        return None
    return v


def _bool(d: dict, key: str, errs: dict):
    v = d.get(key)
    if not isinstance(v, bool):
        errs[key] = "invalid"
    return v


# =====================================================================================================
# 1  Funktionsübersicht: Tarif-Berechtigung vs. Schranken
# =====================================================================================================
PRODUCT_KEYS = ("campaigns", "automation", "events", "forms", "segments", "custom_fields", "tracking", "ai", "inbox", "attachments",
                "contacts_import", "mailboxes", "webmail", "delegation", "collab", "ab_tests", "polls", "preference_center",
                "archive", "migration", "retention", "support", "api_access")
MARKETING_KEYS = {"campaigns", "ab_tests", "polls", "preference_center"}
SENDING_KEYS = {"campaigns", "automation", "events", "forms", "ab_tests", "polls", "preference_center"}
MAIL_INFRA_KEYS = {"mailboxes", "webmail", "delegation", "migration"}


def _sending_blocks(o: dict) -> list[str]:
    b = []
    if o["status"] not in ("active", "onboarding") or o.get("paused_reason"):
        b.append("org_paused")
    if o["sending_mode"] == "locked":
        b.append("sending_locked")
    elif o["sending_mode"] == "internal_only":
        b.append("internal_only")
    return b


@router.get("/api/features")
def features(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.org_features(%s) AS f", (c["org_id"],))
        ent = cur.fetchone()["f"] or {}
        cur.execute("""SELECT o.plan_id, o.status, o.sending_mode, o.marketing_enabled, o.inbox_enabled, l.paused_reason
                         FROM ccm.orgs o LEFT JOIN ccm.org_limits l ON l.org_id = o.org_id WHERE o.org_id = %s""", (c["org_id"],))
        o = cur.fetchone()
        cur.execute("SELECT enabled, provider, model, dpa_version, data_processing_confirmed_at FROM ccm.ai_settings")
        ai_s = cur.fetchone()
        cur.execute("SELECT mode, basis_confirmed_at FROM ccm.tracking_settings")
        tr = cur.fetchone()
    send_b = _sending_blocks(o)
    out = {}
    for k in sorted(set(PRODUCT_KEYS) | {k for k, v in ent.items() if isinstance(v, bool)}):
        entitled = bool(ent.get(k, False))
        blocked, notes = ([] if entitled else ["plan"]), []
        if k in SENDING_KEYS:
            blocked += send_b
        if k in MARKETING_KEYS and not o["marketing_enabled"]:
            blocked.append("marketing_not_approved")
        if k in MAIL_INFRA_KEYS and not mailcow.configured():
            blocked.append("mail_infrastructure_pending")
        if k == "inbox" and not o["inbox_enabled"]:
            blocked.append("inbox_not_enabled")
        if k == "attachments" and os.environ.get("CCM_ATTACHMENTS", "1") != "1":
            blocked.append("attachments_unavailable")
        if k == "ai":
            if not AI.globally_enabled():
                blocked.append("ai_global_off")
            if AI.provider_for(dict(ai_s or {})) is None:
                blocked.append("ai_provider_missing")
            if not (ai_s and ai_s["enabled"] and ai_s["dpa_version"] == AI.DPA_VERSION and ai_s["data_processing_confirmed_at"]):
                blocked.append("ai_org_consent_missing")
            notes.append("ai_per_feature_switches")
        if k == "tracking":
            mode = (tr or {}).get("mode") or "off"
            basis = bool(tr and tr["basis_confirmed_at"])
            if mode == "off":
                blocked.append("tracking_org_off")
                if not basis:
                    blocked.append("tracking_legal_basis_missing")
            elif not basis:
                notes.append("tracking_legal_basis_missing")      # nur aggregiert; empfängerbezogen braucht Rechtsgrundlage
            notes.append("tracking_per_campaign_opt_in")
        out[k] = {"entitled": entitled, "enabled": not blocked, "blocked_by": blocked, "notes": notes}
    out["external_sending"] = {"entitled": True, "enabled": not send_b, "blocked_by": send_b, "notes": []}
    mk = ([] if ent.get("campaigns") else ["plan"]) + ([] if o["marketing_enabled"] else ["marketing_not_approved"]) + send_b
    out["marketing"] = {"entitled": bool(ent.get("campaigns")), "enabled": not mk, "blocked_by": mk,
                        "notes": ["consent_required_per_recipient"]}
    return {"plan_id": o["plan_id"], "features": out}


# =====================================================================================================
# 2  Registrierung (geschlossen, solange CCM_SIGNUP_OPEN != 1)
# =====================================================================================================
def _signup_open() -> bool:
    return os.environ.get("CCM_SIGNUP_OPEN", "0") == "1"


def _require_open():
    if not _signup_open():
        raise Fail(403, "registration_closed")


def deliver_verification(email: str, token: str, locale: str) -> bool:
    """Bestätigungsmail an die registrierende Person. Eine Plattform-Absenderadresse ist noch nicht eingerichtet (Registrierung
    ist geschlossen) – bis dahin wird nichts versendet, nur ein Betriebsereignis gemeldet. Tests ersetzen diese Funktion.
    Integration: siehe docs/SAAS.md (Plattform-Systemmail, Link {PUBLIC_URL}/signup/verify#<token>)."""
    db.ops_event("signup", "verification_mail_unconfigured", None, "warn")
    return False


def _form_token(ts: int | None = None) -> str:
    ts = int(time.time()) if ts is None else ts
    return f"{ts}.{_mac('signup-form', str(ts))}"


def _form_age(tok) -> float | None:
    if not isinstance(tok, str) or "." not in tok or len(tok) > 80:
        return None
    ts, mac = tok.split(".", 1)
    if not ts.isdigit() or not hmac.compare_digest(mac, _mac("signup-form", ts)):
        return None
    age = time.time() - int(ts)
    return age if -5 <= age <= SIGNUP_FORM_MAX_AGE else None


@router.get("/api/signup/status")
def signup_status():
    return {"open": _signup_open()}


@router.get("/api/signup/form")
def signup_form(req: Request):
    _require_open()
    LIMIT.check(f"signup-form:{ip_prefix(client_ip(req))}", 60, 600)
    return {"form_token": _form_token(), "honeypot_field": "website", "min_seconds": SIGNUP_MIN_SECONDS}


@router.get("/api/signup/slug")
def signup_slug(req: Request, value: str = ""):
    """Auch bei geschlossener Registrierung erlaubt (Vorschau im Assistenten), begrenzt je IP-Präfix."""
    LIMIT.check(f"signup-slug:{ip_prefix(client_ip(req))}", 60, 60)
    with _tx() as cur:
        cur.execute("SELECT ccm.signup_slug_check(%s) AS r", (value[:80],))
        r = cur.fetchone()["r"]
    return {"value": r["value"], "available": r["available"], "reason": r["reason"]}


def _signup_input(d: dict) -> tuple[dict, str, str]:
    errs: dict = {}
    display_name = _text(d, "display_name", 120, errs, required=True)
    email = (_text(d, "email", 254, errs, required=True) or "").lower()
    if email and not _EMAIL.match(email):
        errs["email"] = "invalid"
    o = d.get("org")
    if not isinstance(o, dict):
        raise Fail(422, "invalid", {"fields": {"org": "required"}})
    org = {"display_name": _text(o, "display_name", 80, errs, required=True, minlen=2, field="org.display_name"),
           "legal_name": _text(o, "legal_name", 200, errs, field="org.legal_name"),
           "address": _text(o, "address", 500, errs, multiline=True, field="org.address")}
    slug = o.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        errs["org.slug"] = "required"
    kind = o.get("kind")
    if kind not in SIGNUP_KINDS:
        errs["org.kind"] = "invalid"
    org["kind"] = kind
    country = o.get("country")
    if country is not None and (not isinstance(country, str) or not _COUNTRY.match(country.strip().upper())):
        errs["org.country"] = "invalid"
    org["country"] = country.strip().upper() if isinstance(country, str) else None
    loc = o.get("default_locale", "en")
    if loc not in LOCALES:
        errs["org.default_locale"] = "invalid"
    org["default_locale"] = loc
    tz = o.get("timezone", "Asia/Ho_Chi_Minh")
    if not isinstance(tz, str) or not (tz == "UTC" or re.match(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){1,2}$", tz)) or len(tz) > 64:
        errs["org.timezone"] = "invalid"
    org["timezone"] = tz
    for k in ("primary_color", "secondary_color"):
        v = o.get(k)
        if v is not None and (not isinstance(v, str) or not _COLOR.match(v)):
            errs[f"org.{k}"] = "invalid"
        org[k] = v
    s = o.get("sender")
    if s is not None:
        if not isinstance(s, dict):
            errs["org.sender"] = "invalid"
        else:
            sn = {"from_name": _text(s, "from_name", 80, errs, field="org.sender.from_name")}
            if sn["from_name"] and any(ch in sn["from_name"] for ch in '<>"'):
                errs["org.sender.from_name"] = "invalid"
            for k in ("from_email", "reply_to"):
                v = (_text(s, k, 254, errs, field=f"org.sender.{k}") or "").lower() or None
                if v and not _EMAIL.match(v):
                    errs[f"org.sender.{k}"] = "invalid"
                sn[k] = v
            org["sender"] = sn
    dom = o.get("domain")
    if dom is not None:
        if not isinstance(dom, str) or not _DOMAIN.match(dom.strip().lower()) or len(dom) > 253:
            errs["org.domain"] = "invalid"
        else:
            org["domain"] = dom.strip().lower()
    mig = d.get("migration")
    migration = None
    if mig is not None:
        if not isinstance(mig, dict) or mig.get("provider") not in MIGRATION_PROVIDERS:
            errs["migration.provider"] = "invalid"
        else:
            migration = {"provider": mig["provider"]}          # Zugangsdaten nie hier – OAuth/Passwort später serverseitig
    invites = []
    inv = d.get("invites", [])
    if not isinstance(inv, list) or len(inv) > 20:
        errs["invites"] = "invalid"
    else:
        for x in inv:
            e, role = (x, "sender") if isinstance(x, str) else ((x.get("email"), x.get("role", "sender")) if isinstance(x, dict) else (None, None))
            e = e.strip().lower() if isinstance(e, str) else ""
            if not _EMAIL.match(e) or len(e) > 254 or role not in ("admin", "sender", "viewer"):
                errs["invites"] = "invalid"
                break
            invites.append({"email": e, "role": role})
    later = d.get("later", [])
    if not isinstance(later, list) or len(later) > 20 or any(x not in STEPS for x in later):
        errs["later"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    payload = {"display_name": display_name, "org": {k: v for k, v in org.items() if v is not None},
               "migration": migration, "invites": invites, "later": sorted(set(later))}
    return payload, email, slug.strip().lower()


@router.post("/api/signup", status_code=202)
def signup(req: Request, raw: bytes = Depends(raw_body)):
    _require_open()
    ipk = ip_prefix(client_ip(req))
    LIMIT.check(f"signup:{ipk}", 10, 600)
    d = body_json(raw, 20_000)
    accepted = {"ok": True, "status": "pending_verification", "expires_in": 86400}
    if d.get("website"):                     # Honeypot: still annehmen, nichts speichern
        return accepted
    age = _form_age(d.get("form_token"))
    if age is None:
        raise Fail(422, "invalid", {"fields": {"form_token": "invalid"}})
    if age < SIGNUP_MIN_SECONDS:
        raise Fail(422, "invalid", {"fields": {"form_token": "too_fast"}})
    payload, email, slug = _signup_input(d)
    tok = new_token()
    with _tx() as cur:
        cur.execute("SELECT ccm.signup_create(%s,%s,%s::jsonb,%s,%s) AS r", (email, slug, json.dumps(payload), token_hash(tok), ipk))
        cur.fetchone()
    deliver_verification(email, tok, payload["org"].get("default_locale", "en"))
    return accepted


@router.post("/api/signup/verify", status_code=201)
def signup_verify(req: Request, raw: bytes = Depends(raw_body)):
    _require_open()
    LIMIT.check(f"signup-verify:{ip_prefix(client_ip(req))}", 20, 600)
    d = body_json(raw, 2000)
    tok = d.get("token")
    if not isinstance(tok, str) or not _TOKEN.match(tok):
        raise Fail(410, "signup_invalid")
    plan = os.environ.get("CCM_SIGNUP_PLAN", "trial")
    invite = new_token()
    with _tx() as cur:
        cur.execute("SELECT ccm.signup_verify(%s,%s,%s,%s) AS r", (token_hash(tok), token_hash(invite), plan, ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
    db.ops_event("signup", "org_created", r["org_id"], "info")
    return {"org_id": r["org_id"], "display_name": r["display_name"], "plan_id": r["plan_id"], "status": "onboarding",
            "sending_mode": "locked", "invite_url": f"{PUBLIC_URL}/auth/login?invite={invite}",
            "landing_url": f"{PUBLIC_URL}/invite/{invite}", "next": "login"}


# =====================================================================================================
# 3  Onboarding
# =====================================================================================================
def _onboarding(cur, c: dict) -> dict:
    org = c["org_id"]
    cur.execute("SELECT steps, later, data, updated_at FROM ccm.onboarding")
    row = cur.fetchone() or {"steps": {}, "later": [], "data": {}, "updated_at": None}
    cur.execute("""SELECT (o.legal_name IS NOT NULL AND o.legal_address IS NOT NULL) AS profile,
                          (o.logo_png IS NOT NULL OR o.primary_color <> '#0a7fd6' OR o.secondary_color IS NOT NULL) AS branding,
                          EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.is_default AND s.domain_status = 'verified') AS sender,
                          (EXISTS (SELECT 1 FROM ccm.mail_domains d WHERE d.status IN ('verified','active') AND d.deleted_at IS NULL)
                           OR EXISTS (SELECT 1 FROM ccm.sender_identities s WHERE s.domain_status = 'verified')) AS domain,
                          ((SELECT count(*) FROM ccm.org_members(%s)) > 1
                           OR EXISTS (SELECT 1 FROM ccm.invitations i WHERE i.status = 'pending' AND i.expires_at > now())) AS team,
                          EXISTS (SELECT 1 FROM ccm.contacts) AS contacts,
                          EXISTS (SELECT 1 FROM ccm.messages m WHERE m.state IN ('sent','partially_failed')) AS test_mail
                     FROM ccm.orgs o WHERE o.org_id = %s""", (org, org))
    comp = cur.fetchone()
    steps = []
    for k in STEPS:
        computed = comp.get(k) if k in comp else None
        manual = (row["steps"] or {}).get(k)
        status = "done" if computed or manual == "done" else ("skipped" if manual == "skipped" else "open")
        steps.append({"key": k, "status": status, "computed": computed, "manual": manual, "later": k in (row["later"] or [])})
    done = sum(1 for s in steps if s["status"] == "done")
    cur.execute("SELECT ccm.my_profile_state(%s,%s) AS p", (c["user_id"], org))
    ps = cur.fetchone()["p"] or {}
    personal = [{"key": k, "status": "done" if ps.get(k) else "open"} for k in PERSONAL_STEPS]
    pdone = sum(1 for s in personal if s["status"] == "done")
    # Gesamtfortschritt der Person: eigene Schritte, mit org.settings zusätzlich die der Organisation
    own_org = "org.settings" in c["permissions"]
    total = len(PERSONAL_STEPS) + (len(STEPS) if own_org else 0)
    out = {"steps": steps, "later": list(row["later"] or []), "completeness": round(100 * done / len(STEPS)),
           "personal": {"steps": personal, "completeness": round(100 * pdone / len(PERSONAL_STEPS))},
           "overall_completeness": round(100 * (pdone + (done if own_org else 0)) / total),
           "updated_at": row["updated_at"]}
    if "org.settings" in c["permissions"]:
        out["data"] = row["data"] or {}
    return out


@router.get("/api/onboarding")
def onboarding_get(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        return _onboarding(cur, c)


@router.patch("/api/onboarding")
def onboarding_patch(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw, 8000)
    errs = {}
    st = d.get("steps", {})
    if not isinstance(st, dict) or any(k not in STEPS or v not in STEP_STATES for k, v in st.items()):
        errs["steps"] = "invalid"
    later = d.get("later")
    if later is not None and (not isinstance(later, list) or len(later) > 20 or any(x not in STEPS for x in later)):
        errs["later"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur.execute("INSERT INTO ccm.onboarding(org_id) VALUES (%s) ON CONFLICT DO NOTHING", (c["org_id"],))
        cur.execute("SELECT steps, later FROM ccm.onboarding FOR UPDATE")
        cur_ = cur.fetchone()
        steps = dict(cur_["steps"] or {})
        for k, v in st.items():
            if v == "open":
                steps.pop(k, None)
            else:
                steps[k] = v
        cur.execute("UPDATE ccm.onboarding SET steps = %s::jsonb, later = %s, updated_by = %s, updated_at = now()",
                    (json.dumps(steps), sorted(set(later)) if later is not None else cur_["later"], c["user_id"]))
        audit(cur, c, "onboarding.updated", "org", c["org_id"], {"steps": sorted(st)}, req)
        return _onboarding(cur, c)


# =====================================================================================================
# 4  Rollen (Systemrollen unveränderlich, eigene Rollen je Organisation)
# =====================================================================================================
def _roles(cur, c: dict) -> dict:
    org = c["org_id"]
    cur.execute("SELECT role, count(*) AS n FROM ccm.org_members(%s) GROUP BY role", (org,))
    members = {r["role"]: r["n"] for r in cur.fetchall()}
    cur.execute("SELECT role, permission FROM ccm.role_permissions WHERE role = ANY(%s) ORDER BY permission", (list(SYSTEM_ROLES),))
    sysp: dict[str, list] = {r: [] for r in SYSTEM_ROLES}
    for r in cur.fetchall():
        sysp[r["role"]].append(r["permission"])
    items = [{"id": r, "name": r, "system": True, "members": members.get(r, 0), "permissions": sysp[r], "description": None}
             for r in SYSTEM_ROLES]
    cur.execute("""SELECT r.role_id, r.role_key, r.name, r.description, r.updated_at,
                          coalesce((SELECT array_agg(p.permission ORDER BY p.permission) FROM ccm.role_permissions p
                                     WHERE p.role = r.role_key), '{}') AS permissions
                     FROM ccm.custom_roles r ORDER BY lower(r.name)""")
    for r in cur.fetchall():
        items.append({"id": str(r["role_id"]), "name": r["name"], "system": False, "members": members.get(r["role_key"], 0),
                      "permissions": r["permissions"], "description": r["description"], "role_key": r["role_key"],
                      "updated_at": r["updated_at"]})
    cur.execute("SELECT ccm.role_catalogue() AS c")
    cat = cur.fetchone()["c"]
    return {"items": items, "catalogue": cat, "my_role": c["role"], "next_cursor": None}


def _role_uuid(role_id: str) -> str:
    try:
        return str(uuid.UUID(role_id))
    except ValueError:
        raise Fail(404, "not_found") from None


@router.get("/api/roles")
def roles_list(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        return _roles(cur, c)


def _role_body(d: dict, partial: bool) -> tuple:
    errs = {}
    name = d.get("name")
    if (name is not None or not partial) and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 60):
        errs["name"] = "invalid"
    perms = d.get("permissions")
    if (perms is not None or not partial) and (not isinstance(perms, list) or not perms or len(perms) > 100
                                                or any(not isinstance(p, str) or len(p) > 60 for p in perms)):
        errs["permissions"] = "invalid"
    desc = d.get("description")
    if desc is not None and (not isinstance(desc, str) or len(desc) > 300):
        errs["description"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return (name.strip() if isinstance(name, str) else None), perms, desc


@router.post("/api/roles", status_code=201)
def roles_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.roles")
    name, perms, desc = _role_body(body_json(raw, 8000), partial=False)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.custom_role_save(%s,%s,NULL,%s,%s,%s) AS r", (c["org_id"], c["user_id"], name, perms, desc))
        r = cur.fetchone()["r"]
        audit(cur, c, "role.created", "role", r["id"], {"permissions": r["permissions"]}, req)
    return {"id": r["id"], "name": r["name"], "system": False, "members": 0, "permissions": r["permissions"],
            "description": r["description"], "role_key": r["role_key"]}


@router.put("/api/roles/{role_id}")
def roles_update(req: Request, role_id: str, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.roles")
    if role_id in SYSTEM_ROLES:
        raise Fail(409, "system_role_immutable")
    rid = _role_uuid(role_id)
    name, perms, desc = _role_body(body_json(raw, 8000), partial=True)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.custom_role_save(%s,%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], rid, name, perms, desc))
        r = cur.fetchone()["r"]
        audit(cur, c, "role.updated", "role", rid, {"permissions": r["permissions"]}, req)
        return next(x for x in _roles(cur, c)["items"] if x["id"] == rid)


@router.delete("/api/roles/{role_id}", status_code=204)
def roles_delete(req: Request, role_id: str):
    c = ctx(req)
    need(c, "org.roles")
    if role_id in SYSTEM_ROLES:
        raise Fail(409, "system_role_immutable")
    rid = _role_uuid(role_id)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.custom_role_delete(%s,%s,%s) AS r", (c["org_id"], c["user_id"], rid))
        cur.fetchone()
        audit(cur, c, "role.deleted", "role", rid, None, req)
    return Response(status_code=204)


@router.post("/api/roles/{role_id}/members")
def roles_assign(req: Request, role_id: str, raw: bytes = Depends(raw_body)):
    """Mitglied einer Rolle zuordnen: Systemrolle (über ccm.member_change, Regeln aus 040) oder eigene Rolle."""
    c = ctx(req)
    need(c, "org.members")
    d = body_json(raw, 2000)
    try:
        uid = str(uuid.UUID(str(d.get("user_id"))))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"user_id": "invalid"}}) from None
    with _tx(c["org_id"]) as cur:
        if role_id in SYSTEM_ROLES:
            cur.execute("SELECT ccm.member_change(%s,%s,%s,%s,NULL) AS r", (c["org_id"], c["user_id"], uid, role_id))
        else:
            need(c, "org.roles")
            cur.execute("SELECT ccm.custom_role_assign(%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], _role_uuid(role_id), uid))
        r = cur.fetchone()["r"]
        audit(cur, c, "member.role_assigned", "user", uid, {"old_role": r.get("old_role"), "role": r.get("role")}, req)
    return {"user_id": uid, "role": r.get("role"), "old_role": r.get("old_role")}


# =====================================================================================================
# 5  Sicherheitsrichtlinien
# =====================================================================================================
SEC_DEFAULTS = {"session_hours": 12, "allowed_domains": [], "external_approval": False, "attachment_policy": "scan",
                "audit_retention_days": 365}


def _security(cur) -> dict:
    cur.execute("SELECT session_hours, allowed_domains, external_approval, attachment_policy, audit_retention_days, updated_at "
                "FROM ccm.org_security")
    s = cur.fetchone() or dict(SEC_DEFAULTS, updated_at=None)
    cur.execute("SELECT external_forwarding FROM ccm.mail_settings")
    m = cur.fetchone()
    return {"require_mfa": True, "require_mfa_read_only": True, "session_hours": s["session_hours"],
            "session_hours_effective": min(s["session_hours"], SESSION_TTL // 3600),
            "allowed_domains": list(s["allowed_domains"]), "external_approval": s["external_approval"],
            "block_forwarding": not (m and m["external_forwarding"]), "attachment_policy": s["attachment_policy"],
            "attachment_scan": "always", "audit_retention_days": s["audit_retention_days"], "updated_at": s["updated_at"]}


@router.get("/api/org/security")
def security_get(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _tx(c["org_id"]) as cur:
        return _security(cur)


@router.put("/api/org/security")
def security_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 8000)
    errs, sets = {}, {}
    unknown = set(d) - {"require_mfa", "session_hours", "allowed_domains", "external_approval", "block_forwarding",
                        "attachment_policy", "audit_retention_days", "require_mfa_read_only", "session_hours_effective",
                        "attachment_scan", "updated_at"}
    for k in unknown:
        errs[k] = "unknown"
    if "require_mfa" in d and d["require_mfa"] is not True:
        errs["require_mfa"] = "read_only"            # MFA ist Pflicht der Plattform (eigene Anmeldung), nicht abschaltbar
    if "session_hours" in d:
        sets["session_hours"] = _int(d, "session_hours", 1, 720, errs)
    if "allowed_domains" in d:
        v = d["allowed_domains"]
        if not isinstance(v, list) or len(v) > 20 or any(not isinstance(x, str) or not _DOMAIN.match(x.strip().lower())
                                                         or len(x) > 253 for x in v):
            errs["allowed_domains"] = "invalid"
        else:
            sets["allowed_domains"] = sorted({x.strip().lower() for x in v})
    if "external_approval" in d:
        sets["external_approval"] = _bool(d, "external_approval", errs)
    if "attachment_policy" in d:
        if d["attachment_policy"] not in ("allow", "scan", "block_risky"):
            errs["attachment_policy"] = "invalid"
        sets["attachment_policy"] = d["attachment_policy"]
    if "audit_retention_days" in d:
        sets["audit_retention_days"] = _int(d, "audit_retention_days", 365, 3650, errs)
    block_fwd = _bool(d, "block_forwarding", errs) if "block_forwarding" in d else None
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        if sets:
            cols = ", ".join(sets)
            cur.execute(f"""INSERT INTO ccm.org_security(org_id, {cols}, updated_by) VALUES (%s, {', '.join(['%s'] * len(sets))}, %s)
                            ON CONFLICT (org_id) DO UPDATE SET {', '.join(f'{k} = EXCLUDED.{k}' for k in sets)},
                                   updated_by = EXCLUDED.updated_by, updated_at = now()""",
                        [c["org_id"], *sets.values(), c["user_id"]])
        if block_fwd is not None:
            cur.execute("""INSERT INTO ccm.mail_settings(org_id, external_forwarding, updated_by) VALUES (%s,%s,%s)
                           ON CONFLICT (org_id) DO UPDATE SET external_forwarding = EXCLUDED.external_forwarding,
                                  updated_by = EXCLUDED.updated_by, updated_at = now()""", (c["org_id"], not block_fwd, c["user_id"]))
        changed = sorted(sets) + (["block_forwarding"] if block_fwd is not None else [])
        audit(cur, c, "org.security", "org", c["org_id"], {"fields": changed}, req)
        return _security(cur)


# =====================================================================================================
# 6  Aufbewahrung
# =====================================================================================================
RET_DEFAULTS = {"trash_days": 30, "restore_days": 30, "mail_years": None, "campaign_years": None, "legal_hold": False,
                "legal_hold_reason": None, "delete_after": "never", "last_run_at": None, "last_result": None, "updated_at": None}
RET_COLS = "trash_days, restore_days, mail_years, campaign_years, legal_hold, legal_hold_reason, delete_after, last_run_at, last_result, updated_at"


def _retention(cur) -> dict:
    cur.execute(f"SELECT {RET_COLS} FROM ccm.org_retention")
    return dict(cur.fetchone() or RET_DEFAULTS)


@router.get("/api/org/retention")
def retention_get(req: Request):
    c = ctx(req)
    need(c, "org.settings")
    with _tx(c["org_id"]) as cur:
        return _retention(cur)


@router.put("/api/org/retention")
def retention_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.retention")
    d = body_json(raw, 4000)
    errs, sets = {}, {}
    for k in d:
        if k not in ("trash_days", "restore_days", "mail_years", "campaign_years", "legal_hold", "legal_hold_reason", "delete_after",
                     "last_run_at", "last_result", "updated_at"):
            errs[k] = "unknown"
    for k in ("trash_days", "restore_days"):
        if k in d:
            sets[k] = _int(d, k, 1, 90, errs)
    for k in ("mail_years", "campaign_years"):
        if k in d:
            sets[k] = _int(d, k, 1, 30, errs, nullable=True)
    if "legal_hold" in d:
        sets["legal_hold"] = _bool(d, "legal_hold", errs)
    if "legal_hold_reason" in d:
        sets["legal_hold_reason"] = _text(d, "legal_hold_reason", 200, errs)
    if "delete_after" in d:
        if d["delete_after"] not in ("never", "archive", "delete"):
            errs["delete_after"] = "invalid"
        sets["delete_after"] = d["delete_after"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur_ = _retention(cur)
        new = {**cur_, **sets}
        if new["restore_days"] > new["trash_days"]:
            raise Fail(422, "invalid", {"fields": {"restore_days": "exceeds_trash_days"}})
        if sets:
            cols = ", ".join(sets)
            cur.execute(f"""INSERT INTO ccm.org_retention(org_id, {cols}, updated_by) VALUES (%s, {', '.join(['%s'] * len(sets))}, %s)
                            ON CONFLICT (org_id) DO UPDATE SET {', '.join(f'{k} = EXCLUDED.{k}' for k in sets)},
                                   updated_by = EXCLUDED.updated_by, updated_at = now()""",
                        [c["org_id"], *sets.values(), c["user_id"]])
            audit(cur, c, "org.retention", "org", c["org_id"],
                  {"fields": sorted(sets), "legal_hold": new["legal_hold"], "delete_after": new["delete_after"]}, req)
        return _retention(cur)


@router.get("/api/org/retention/preview")
def retention_preview(req: Request):
    c = ctx(req)
    need(c, "org.settings")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.retention_preview(%s) AS r", (c["org_id"],))
        return cur.fetchone()["r"]


# =====================================================================================================
# 7  Abrechnung: Rechnungen, Zusatzpakete (keine Preise in diesem Repository)
# =====================================================================================================
def _invoice_link(inv_id: str) -> str:
    exp = int(time.time()) + INVOICE_LINK_SECONDS
    return f"{PUBLIC_URL}/api/billing/invoices/{inv_id}/pdf?exp={exp}&sig={_mac('invoice', f'{inv_id}:{exp}')}"


@router.get("/api/billing/invoices")
def invoices_list(req: Request):
    c = ctx(req)
    need(c, "billing.read")
    with _tx(c["org_id"]) as cur:
        cur.execute("""SELECT invoice_id, number, title, status, period_start, period_end, issued_at, due_at, updated_at,
                              (pdf IS NOT NULL) AS has_pdf
                         FROM ccm.invoices ORDER BY coalesce(issued_at, created_at) DESC LIMIT 200""")
        rows = cur.fetchall()
    return {"items": [{"id": str(r["invoice_id"]), "name": r["title"], "number": r["number"], "status": r["status"],
                       "period_start": r["period_start"], "period_end": r["period_end"], "issued_at": r["issued_at"],
                       "due_at": r["due_at"], "updated_at": r["updated_at"],
                       "download_url": _invoice_link(str(r["invoice_id"])) if r["has_pdf"] else None} for r in rows],
            "next_cursor": None}


@router.get("/api/billing/invoices/{invoice_id}/pdf")
def invoice_pdf(req: Request, invoice_id: uuid.UUID, exp: int = 0, sig: str = ""):
    c = ctx(req)
    need(c, "billing.read")
    iid = str(invoice_id)
    if exp < time.time() or exp > time.time() + INVOICE_LINK_SECONDS + 5 or \
            not hmac.compare_digest(sig.encode(), _mac("invoice", f"{iid}:{exp}").encode()):
        raise Fail(403, "link_expired")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT number, pdf FROM ccm.invoices WHERE invoice_id = %s", (iid,))
        r = cur.fetchone()
    if not r or r["pdf"] is None:
        raise Fail(404, "not_found")
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", r["number"] or iid)[:60]
    resp = Response(bytes(r["pdf"]), media_type="application/pdf")
    resp.headers["Content-Disposition"] = f'attachment; filename="invoice-{name}.pdf"'
    return resp


def _loc(v: dict, locale: str) -> str | None:
    if not isinstance(v, dict):
        return None
    return v.get(locale) or v.get("en") or next(iter(v.values()), None)


@router.get("/api/billing/addons")
def addons_list(req: Request):
    c = ctx(req)
    need(c, "billing.read")
    loc = c.get("locale") or "en"
    with _tx(c["org_id"]) as cur:
        cur.execute("""SELECT a.addon_id, a.name, a.description,
                              EXISTS (SELECT 1 FROM ccm.org_addons x WHERE x.addon_id = a.addon_id AND x.status = 'active') AS active,
                              EXISTS (SELECT 1 FROM ccm.change_requests r WHERE r.kind = 'addon_request' AND r.status = 'pending'
                                        AND r.payload->>'addon_id' = a.addon_id) AS requested
                         FROM ccm.addons a WHERE a.active ORDER BY a.sort, a.addon_id""")
        rows = cur.fetchall()
    return {"items": [{"id": r["addon_id"], "name": _loc(r["name"], loc), "description": _loc(r["description"], loc),
                       "active": r["active"], "requested": r["requested"]} for r in rows], "next_cursor": None}


@router.post("/api/billing/addons/{addon_id}/request", status_code=201)
def addons_request(req: Request, addon_id: str):
    c = ctx(req)
    need(c, "billing.manage")
    if not re.match(r"^[a-z][a-z0-9_-]{1,39}$", addon_id):
        raise Fail(404, "not_found")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.addon_request(%s,%s,%s) AS r", (c["org_id"], c["user_id"], addon_id))
        r = cur.fetchone()["r"]
        audit(cur, c, "billing.addon_requested", "change_request", r["request_id"], {"addon_id": addon_id}, req)
    db.ops_event("billing", "addon_requested", c["org_id"], "info")
    return r


# =====================================================================================================
# 8  Support (ohne Mail-Inhalte und ohne Dateien)
# =====================================================================================================
def _ticket_out(t: dict, replies: list | None = None) -> dict:
    out = {"id": str(t["ticket_id"]), "subject": t["subject"], "status": t["status"], "page": t["page"],
           "created_at": t["created_at"], "updated_at": t["updated_at"], "mine": t.get("mine")}
    if replies is not None:
        out.update({"message": t["message"], "context": t["context"], "replies": replies})
    return out


def _ticket_scope(c: dict) -> tuple[str, list]:
    return ("TRUE", []) if "support.read_org" in c["permissions"] else ("created_by = %s", [c["user_id"]])


@router.post("/api/support", status_code=201)
def support_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "support.write")
    LIMIT.check(f"support:{c['user_id']}", 10, 3600)
    d = body_json(raw, 12_000)
    errs = {}
    subject = _text(d, "subject", 200, errs, required=True)
    message = _text(d, "message", 5000, errs, required=True, multiline=True)
    page = _text(d, "page", 300, errs)
    if page and not page.startswith("/"):
        errs["page"] = "invalid"
    ctx_ = d.get("context") or {}
    if not isinstance(ctx_, dict) or len(ctx_) > 20 or any(
            not _CTX_KEY.match(str(k)) or not (isinstance(v, (bool, int, float)) or (isinstance(v, str) and len(v) <= 200)) or v is None
            for k, v in ctx_.items()):
        errs["context"] = "invalid"
    if "attachments" in d or "files" in d:
        errs["attachments"] = "not_allowed"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        cur.execute("""INSERT INTO ccm.support_tickets(org_id, created_by, subject, message, context, page)
                       VALUES (%s,%s,%s,%s,%s::jsonb,%s) RETURNING *, true AS mine""",
                    (c["org_id"], c["user_id"], subject, message, json.dumps(ctx_), page))
        t = cur.fetchone()
        audit(cur, c, "support.created", "support_ticket", str(t["ticket_id"]), None, req)
    db.ops_event("support", "ticket_created", c["org_id"], "info")
    return _ticket_out(t, [])


@router.get("/api/support")
def support_list(req: Request, status: str = ""):
    c = ctx(req)
    need(c, "support.write")
    if status and status not in ("open", "answered", "closed"):
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    where, args = _ticket_scope(c)
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""SELECT ticket_id, subject, status, page, created_at, updated_at, (created_by = %s) AS mine
                          FROM ccm.support_tickets WHERE {where} AND (%s = '' OR status = %s)
                         ORDER BY updated_at DESC LIMIT 200""", [c["user_id"], *args, status, status])
        return {"items": [_ticket_out(t) for t in cur.fetchall()], "next_cursor": None}


def _ticket(cur, c: dict, ticket_id: str) -> dict:
    where, args = _ticket_scope(c)
    cur.execute(f"SELECT *, (created_by = %s) AS mine FROM ccm.support_tickets WHERE ticket_id = %s AND {where}",
                [c["user_id"], ticket_id, *args])
    t = cur.fetchone()
    if not t:
        raise Fail(404, "not_found")
    cur.execute("SELECT reply_id, author, body, created_at FROM ccm.support_replies WHERE ticket_id = %s ORDER BY created_at",
                (ticket_id,))
    return _ticket_out(t, [{"id": str(r["reply_id"]), "author": r["author"], "body": r["body"], "created_at": r["created_at"]}
                           for r in cur.fetchall()])


@router.get("/api/support/{ticket_id}")
def support_get(req: Request, ticket_id: uuid.UUID):
    c = ctx(req)
    need(c, "support.write")
    with _tx(c["org_id"]) as cur:
        return _ticket(cur, c, str(ticket_id))


@router.post("/api/support/{ticket_id}/replies", status_code=201)
def support_reply(req: Request, ticket_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "support.write")
    LIMIT.check(f"support:{c['user_id']}", 10, 3600)
    errs = {}
    body = _text(body_json(raw, 12_000), "message", 5000, errs, required=True, multiline=True)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        t = _ticket(cur, c, str(ticket_id))
        if t["status"] == "closed":
            raise Fail(409, "request_closed")
        cur.execute("INSERT INTO ccm.support_replies(org_id, ticket_id, author, author_user, body) VALUES (%s,%s,'user',%s,%s)",
                    (c["org_id"], str(ticket_id), c["user_id"], body))
        cur.execute("UPDATE ccm.support_tickets SET status = 'open', updated_at = now() WHERE ticket_id = %s", (str(ticket_id),))
        audit(cur, c, "support.replied", "support_ticket", str(ticket_id), None, req)
        out = _ticket(cur, c, str(ticket_id))
    db.ops_event("support", "ticket_reply", c["org_id"], "info")
    return out


@router.post("/api/support/{ticket_id}/close")
def support_close(req: Request, ticket_id: uuid.UUID):
    c = ctx(req)
    need(c, "support.write")
    with _tx(c["org_id"]) as cur:
        _ticket(cur, c, str(ticket_id))
        cur.execute("UPDATE ccm.support_tickets SET status = 'closed', closed_at = now(), updated_at = now() WHERE ticket_id = %s",
                    (str(ticket_id),))
        audit(cur, c, "support.closed", "support_ticket", str(ticket_id), None, req)
        return _ticket(cur, c, str(ticket_id))


# =====================================================================================================
# 9  Systemmeldungen für Mandanten
# =====================================================================================================
@router.get("/api/notices")
def notices(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.notices_for(%s) AS r", (c["org_id"],))
        return {"items": cur.fetchone()["r"], "next_cursor": None}


# =====================================================================================================
# 10 Betreiber (Erweiterung von /api/admin; Prüfung wie r_admin: Nicht-Betreiber 404, MFA, Schreiben nach Rolle)
# =====================================================================================================
def _op(req: Request, write: bool = False):
    from .r_admin import _op as admin_op       # gleiche Betreiberprüfung inkl. MFA wie die Konsole
    return admin_op(req, write)


def _aip(req: Request):
    return ip_prefix(client_ip(req))


def _acall(sql: str, args: tuple):
    with _tx() as cur:
        cur.execute(sql, args)
        return cur.fetchone()["r"]


@router.get("/api/admin/quotas")
def admin_quotas(req: Request):
    th, _ = _op(req)
    return {"items": _acall("SELECT ccm.admin_quotas(%s,%s) AS r", (th, _aip(req))), "next_cursor": None}


@router.get("/api/admin/subscriptions")
def admin_subscriptions(req: Request):
    th, _ = _op(req)
    return {"items": _acall("SELECT ccm.admin_subscriptions(%s,%s) AS r", (th, _aip(req))), "next_cursor": None}


@router.get("/api/admin/domains/overview")
def admin_domain_overview(req: Request):
    th, _ = _op(req)
    return {"items": _acall("SELECT ccm.admin_domain_overview(%s,%s) AS r", (th, _aip(req))), "next_cursor": None}


@router.get("/api/admin/health")
def admin_health(req: Request):
    th, _ = _op(req)
    t0 = time.perf_counter()
    with _tx() as cur:
        cur.execute("SELECT 1 AS ok")
        cur.fetchone()
    latency = round((time.perf_counter() - t0) * 1000, 1)
    h = _acall("SELECT ccm.admin_health(%s,%s) AS r", (th, _aip(req)))
    now = h["now"]
    comps = [{"component": "database", "status": "ok" if latency < 250 else "warn", "latency_ms": latency, "at": now}]
    q = h["send_queue"]
    comps.append({"component": "send_queue", "status": "warn" if (q["oldest_due_seconds"] or 0) > 900 else "ok", "latency_ms": None,
                  "at": now, "detail": q})
    sm = h["system_mails"]
    comps.append({"component": "system_mails", "status": "warn" if (sm["oldest_due_seconds"] or 0) > 900 else "ok", "latency_ms": None,
                  "at": now, "detail": sm})
    workers = h["workers"]
    if not workers:
        comps.append({"component": "worker", "status": "unknown", "latency_ms": None, "at": now, "detail": {"reason": "no_heartbeat"}})
    for w in workers:
        comps.append({"component": f"worker:{w['worker']}", "status": "ok" if w["age_seconds"] < 300 else "stale", "latency_ms": None,
                      "at": w["last_seen"], "detail": {"age_seconds": w["age_seconds"]}})
    comps.append({"component": "mail_infrastructure", "status": "ok" if mailcow.configured() else "pending", "latency_ms": None,
                  "at": now})
    comps.append({"component": "ai", "status": "ok" if AI.globally_enabled() else "off", "latency_ms": None, "at": now})
    for comp in sorted(set(h["errors_24h"]) | set(h["warnings_24h"])):
        comps.append({"component": f"events:{comp}", "status": "error" if comp in h["errors_24h"] else "warn", "latency_ms": None,
                      "at": now, "detail": {"errors_24h": h["errors_24h"].get(comp, 0), "warnings_24h": h["warnings_24h"].get(comp, 0)}})
    bad = [x for x in comps if x["status"] in ("error", "stale", "warn")]
    overall = "ok" if not bad else "degraded"      # „down“ erkennt der externe Monitor (/healthz), nicht diese Seite
    return {"status": overall, "items": comps, "paused_orgs": h["paused_orgs"], "mail_sync_errors": h["mail_sync_errors"],
            "support_open": h["support_open"], "next_cursor": None}


@router.get("/api/admin/notices")
def admin_notices(req: Request):
    th, _ = _op(req)
    return {"items": _acall("SELECT ccm.admin_notices(%s,%s) AS r", (th, _aip(req))), "next_cursor": None}


NOTICE_KEYS = {"title", "body", "severity", "org_ids", "starts_at", "ends_at", "active",
               # Störungen/Wartungen (201_ops, Strang Betrieb)
               "kind", "status", "components", "public", "internal_notes", "window_starts_at", "window_ends_at",
               "security_incident_id", "update_message"}


def _notice_body(raw: bytes) -> dict:
    d = body_json(raw, 10_000)
    bad = {k: "unknown" for k in d if k not in NOTICE_KEYS}
    if bad:
        raise Fail(422, "invalid", {"fields": bad})
    return d


@router.post("/api/admin/notices", status_code=201)
def admin_notice_create(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    return _acall("SELECT ccm.admin_notice_put(%s,NULL,%s::jsonb,%s) AS r", (th, json.dumps(_notice_body(raw)), _aip(req)))


@router.put("/api/admin/notices/{notice_id}")
def admin_notice_update(req: Request, notice_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    return _acall("SELECT ccm.admin_notice_put(%s,%s,%s::jsonb,%s) AS r", (th, notice_id, json.dumps(_notice_body(raw)), _aip(req)))


@router.delete("/api/admin/notices/{notice_id}", status_code=204)
def admin_notice_delete(req: Request, notice_id: uuid.UUID):
    th, _ = _op(req, write=True)
    with _tx() as cur:
        cur.execute("SELECT ccm.admin_notice_delete(%s,%s,%s)", (th, notice_id, _aip(req)))
    return Response(status_code=204)


@router.get("/api/admin/support")
def admin_support(req: Request, status: str = ""):
    th, _ = _op(req)
    if status and status not in ("open", "answered", "closed"):
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    return {"items": _acall("SELECT ccm.admin_support(%s,%s,%s) AS r", (th, status or None, _aip(req))), "next_cursor": None}


@router.get("/api/admin/support/{ticket_id}")
def admin_support_ticket(req: Request, ticket_id: uuid.UUID):
    th, _ = _op(req)
    return _acall("SELECT ccm.admin_support_ticket(%s,%s,%s) AS r", (th, ticket_id, _aip(req)))


@router.post("/api/admin/support/{ticket_id}/reply")
def admin_support_reply(req: Request, ticket_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req)
    d = body_json(raw, 12_000)
    if not isinstance(d.get("message"), str):
        raise Fail(422, "invalid", {"fields": {"message": "required"}})
    return _acall("SELECT ccm.admin_support_update(%s,%s,%s,%s,%s) AS r", (th, ticket_id, d["message"], bool(d.get("close")), _aip(req)))


@router.post("/api/admin/support/{ticket_id}/close")
def admin_support_close(req: Request, ticket_id: uuid.UUID):
    th, _ = _op(req)
    return _acall("SELECT ccm.admin_support_update(%s,%s,NULL,true,%s) AS r", (th, ticket_id, _aip(req)))


__all__ = ["router", "deliver_verification", "COOKIE"]
