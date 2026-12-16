"""RyhCC Mail – API (FastAPI). Vertrag: api/openapi.yaml.
Sitzungs-Cookie __Host-ccm (HttpOnly, Secure, SameSite=Strict); jede Änderung verlangt X-CCM-Request: 1 und die eigene Herkunft.
Die org_id kommt nur aus der Sitzung. Mandantendaten nur über db.tenant() (RLS)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from urllib.parse import quote

import jwt
from fastapi import Depends, FastAPI, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse

from . import content as C
from . import csvimport, db, oidc, zitadel_users
from .resend import verify_webhook
from .security import Fail, fingerprint, ip_prefix, new_token, token_hash

app = FastAPI(title="RyhCC Mail", docs_url=None, redoc_url=None, openapi_url=None)
PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
ORIGINS = {PUBLIC_URL}
COOKIE, LOGIN_COOKIE = "__Host-ccm", "__Host-ccm-login"
SESSION_TTL = 12 * 3600
ALLOWED_EXT = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
               "webp": "image/webp", "txt": "text/plain", "csv": "text/csv", "ics": "text/calendar",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
               "odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
               "odp": "application/vnd.oasis.opendocument.presentation"}
MAGIC = {"pdf": [b"%PDF-"], "png": [b"\x89PNG\r\n\x1a\n"], "jpg": [b"\xff\xd8\xff"], "jpeg": [b"\xff\xd8\xff"],
         "gif": [b"GIF87a", b"GIF89a"], "webp": [b"RIFF"], "docx": [b"PK\x03\x04"], "xlsx": [b"PK\x03\x04"],
         "pptx": [b"PK\x03\x04"], "odt": [b"PK\x03\x04"], "ods": [b"PK\x03\x04"], "odp": [b"PK\x03\x04"]}
TEXT_EXT = {"txt", "csv", "ics"}


# ---------------------------------------------------------------- Hilfen
class _Limiter:
    """Einfache Begrenzung je Schlüssel im Prozess (Login, Uploads). Mengenlimits für Versand liegen in der DB."""
    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str, n: int, per: int):
        now, q = time.time(), self.hits[key]
        while q and q[0] < now - per:
            q.popleft()
        if len(q) >= n:
            db.ops_event("api", "rate_limited:" + key.split(":", 1)[0], None, "warn")
            raise Fail(429, "rate_limited")
        q.append(now)


LIMIT = _Limiter()


def client_ip(req: Request) -> str | None:
    # Caddy setzt X-Forwarded-For; die API ist nur über Caddy erreichbar (127.0.0.1).
    return (req.headers.get("x-forwarded-for") or (req.client.host if req.client else "") or "").split(",")[0].strip() or None


def ctx(req: Request) -> dict:
    tok = req.cookies.get(COOKIE)
    if not tok:
        raise Fail(401, "unauthenticated")
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.session_resolve(%s)", (token_hash(tok),))
        row = cur.fetchone()
    if not row:
        raise Fail(401, "unauthenticated")
    return row


def need(c: dict, perm: str):
    if perm not in c["permissions"]:
        raise Fail(403, "forbidden")


def body_json(raw: bytes, max_len: int = 400_000) -> dict:
    if len(raw) > max_len:
        raise Fail(413, "too_large")
    try:
        d = json.loads(raw or b"{}")
    except ValueError:
        raise Fail(422, "invalid") from None
    if not isinstance(d, dict):
        raise Fail(422, "invalid")
    return d


def enc_cursor(at, id_) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{id_}".encode()).decode()


def dec_cursor(c: str | None):
    if not c:
        return None
    try:
        at, id_ = base64.urlsafe_b64decode(c.encode()).decode().split("|")
        return datetime.fromisoformat(at), str(uuid.UUID(id_))
    except (ValueError, TypeError):
        raise Fail(422, "invalid") from None


def lim(n: int | None) -> int:
    return max(1, min(int(n or 50), 100))


def addr_list(v, field: str) -> list[dict]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 50:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    out = []
    for a in v:
        if not isinstance(a, dict) or not C.valid_email(str(a.get("email", ""))):
            raise Fail(422, "invalid", {"fields": {field: "recipient_invalid"}})
        name = a.get("name") or ""
        if not isinstance(name, str) or "\r" in name or "\n" in name:
            raise Fail(422, "invalid", {"fields": {field: "recipient_invalid"}})
        name = name[:120]
        try:
            cid = str(uuid.UUID(str(a["contact_id"]))) if a.get("contact_id") else None
        except ValueError:
            raise Fail(422, "invalid", {"fields": {field: "recipient_invalid"}}) from None
        out.append({"email": a["email"].strip(), "name": name or None, "contact_id": cid})
    return out


def audit(cur, c: dict, action: str, ttype: str | None, tid: str | None, details: dict | None = None, req: Request | None = None):
    cur.execute("SELECT ccm.app_log(%s,%s,%s,%s,%s,%s)",
                (c["user_id"], action, ttype, tid, json.dumps(details or {}), ip_prefix(client_ip(req)) if req else None))


def quota(cur, org: str, kind: str, adding: int, lock: bool = True):
    """Kontingent (ccm.quota_check) prüfen, sonst 429 limit_reached mit Details. lock: parallele Anlagen je Organisation
    und Art serialisieren (Sperre bis Transaktionsende)."""
    if lock:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ccm.quota:{kind}:{org}",))
    cur.execute("SELECT ccm.quota_check(%s,%s,%s) AS q", (org, kind, adding))
    q = cur.fetchone()["q"]
    if not q.get("allowed", True):
        raise Fail(429, "limit_reached", q)


# ---------------------------------------------------------------- Middleware
@app.exception_handler(Fail)
async def _fail(_req, e: Fail):
    body = {"error": e.code}
    if e.details:
        body["details"] = e.details
    return JSONResponse(body, status_code=e.status)


from fastapi.exceptions import RequestValidationError  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402



async def raw_body(req: Request) -> bytes:
    """Body asynchron lesen; der Endpunkt selbst läuft synchron im Threadpool (DB-Aufrufe blockieren die Event-Loop nicht)."""
    return await req.body()

@app.exception_handler(RequestValidationError)
async def _invalid(req: Request, e: RequestValidationError):
    locs = [list(err.get("loc", [])) for err in e.errors()]
    if any(loc and loc[0] == "path" for loc in locs):
        return JSONResponse({"error": "not_found"}, status_code=404)
    fields = {str(loc[-1]): "invalid" for loc in locs if loc}
    return JSONResponse({"error": "invalid", "details": {"fields": fields}}, status_code=422)


@app.exception_handler(StarletteHTTPException)
async def _http(_req, e: StarletteHTTPException):
    code = {404: "not_found", 405: "not_found", 401: "unauthenticated", 403: "forbidden", 413: "too_large"}.get(e.status_code, "error")
    return JSONResponse({"error": code}, status_code=e.status_code)


@app.middleware("http")
async def guard(req: Request, call_next):
    path = req.url.path
    if req.method not in ("GET", "HEAD", "OPTIONS") and not path.startswith("/hooks/"):
        origin = req.headers.get("origin")
        if req.headers.get("x-ccm-request") != "1" or (origin and origin not in ORIGINS):
            return JSONResponse({"error": "csrf"}, status_code=403)
    resp = await call_next(req)
    resp.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    # Logo (org_logo_public) und öffentliche Statusdaten (r_ops.public_status): eigenes öffentliches Caching
    if not ((path.startswith(("/brand/", "/api/public/legal")) or path == "/api/public/status") and resp.status_code == 200):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- Gesundheit
@app.get("/healthz")
def healthz():
    with db.system() as cur:
        cur.execute("SELECT 1 AS ok")
        cur.fetchone()
    return {"ok": True}


# ---------------------------------------------------------------- Anmeldung
def _set_cookie(resp: Response, name: str, val: str, max_age: int, samesite: str = "strict"):
    resp.set_cookie(name, val, max_age=max_age, path="/", secure=True, httponly=True, samesite=samesite)


@app.get("/auth/login")
def auth_login(req: Request, return_to: str = "/", invite: str = ""):
    LIMIT.check(f"login:{ip_prefix(client_ip(req))}", 30, 300)
    if not os.environ.get("CCM_OIDC_CLIENT_ID"):
        from fastapi.responses import HTMLResponse
        return HTMLResponse("<!doctype html><meta charset=utf-8><title>RyhCC Mail</title>"
                            "<p style=\"font-family:sans-serif;margin:3em\">Sign-in is not available yet. Please try again later.</p>",
                            status_code=503)
    state, nonce = new_token(), new_token()
    verifier, challenge = oidc.pkce()
    # Einladung (Strang Organisation): nur der Hash wird im Anmeldevorgang gemerkt; Rücksprung zur Landeseite der Einladung
    invite_hash = None
    if invite and 32 <= len(invite) <= 128 and all(ch.isalnum() or ch in "-_" for ch in invite):
        invite_hash, return_to = token_hash(invite), f"/invite/{invite}"
    with db.system() as cur:
        cur.execute("SELECT ccm.login_begin_v2(%s,%s,%s,%s,%s)", (token_hash(state), nonce, verifier, return_to, invite_hash))
    r = RedirectResponse(oidc.authorize_url(state, nonce, challenge), status_code=302)
    # Lax: der Rücksprung von der Anmeldung (auth.ccmail.beryh.com) ist eine Top-Level-Navigation von fremder Seite
    _set_cookie(r, LOGIN_COOKIE, state, 600, samesite="lax")
    return r


PENDING_COOKIE = "__Host-ccm-pending"
LOGIN_ERRORS = ("no_membership", "account_disabled", "invite_invalid", "invite_used", "invite_expired", "invite_email_unverified",
                "invite_email_mismatch", "invite_org_mismatch", "limit_reached")


def amr_has_mfa(amr) -> bool:
    """Wie ccm.session_set_mfa (090): mfa/otp/u2f/webauthn oder Passkey (user + hwk|swk)."""
    a = {str(x).strip().lower() for x in amr} if isinstance(amr, list) else set()
    return bool(a & {"mfa", "otp", "u2f", "webauthn"}) or (bool(a & {"hwk", "swk"}) and "user" in a)


@app.get("/auth/callback")
def auth_callback(req: Request, code: str = "", state: str = "", error: str = ""):
    flow = None
    LIMIT.check(f"callback:{ip_prefix(client_ip(req))}", 30, 300)   # Strang Härtung: wie /auth/login

    def fail(reason: str, pending: str | None = None):
        # Mit Einladung zurück auf deren Landeseite (/invite/<token>?error=…), sonst /login?error=…
        inv = flow and flow.get("invite_hash") and (flow.get("return_to") or "").startswith("/invite/")
        r = RedirectResponse(f"{flow['return_to'] if inv else '/login'}?error={reason}", status_code=302)
        r.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        if pending:
            _set_cookie(r, PENDING_COOKIE, pending, 900)
        return r
    if error or not code or not state:
        return fail("login_failed")
    # Bindung an den Browser, der die Anmeldung begonnen hat (gegen Login-CSRF)
    if not req.cookies.get(LOGIN_COOKIE) or req.cookies.get(LOGIN_COOKIE) != state:
        return fail("login_failed")
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.login_take_v2(%s)", (token_hash(state),))
        flow = cur.fetchone()
    if not flow:
        return fail("login_failed")
    try:
        tokens = oidc.exchange(code, flow["code_verifier"])
        claims = oidc.verify_id_token(tokens["id_token"], flow["nonce"])
    except (jwt.PyJWTError, KeyError, ValueError, Exception):  # noqa: BLE001 – nie Details an den Browser
        return fail("login_failed")
    if claims.get("email") and claims.get("email_verified") is False:
        return fail("invite_email_unverified" if flow["invite_hash"] else "login_failed")
    # Strang Härtung: MFA-Pflicht (Organisationsrichtlinie require_mfa) über amr aus dem ID-Token, Plattformvorgabe der eigenen Anmeldung
    # einschalten (CCM_REQUIRE_MFA=1, siehe docs/SICHERHEIT-BESTAND.md). Ohne zweiten Faktor wird keine Sitzung angelegt.
    if os.environ.get("CCM_REQUIRE_MFA") == "1" and not amr_has_mfa(claims.get("amr")):
        return fail("mfa_required")
    tok, pend = new_token(), new_token()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.login_complete_v2(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::interval,%s) AS r",
                        (claims["iss"], claims["sub"], claims.get("email"), claims.get("email_verified") is True,
                         claims.get("name") or claims.get("preferred_username"), claims.get("urn:zitadel:iam:user:resourceowner:id"),
                         flow["invite_hash"], token_hash(tok), token_hash(pend), f"{SESSION_TTL} seconds",
                         ip_prefix(client_ip(req))))
            res = cur.fetchone()["r"]
    except Fail:
        return fail("login_failed")
    if "error" in res:
        return fail(res["error"] if res["error"] in LOGIN_ERRORS else "login_failed", pend if res.get("pending") else None)
    # Betreiberkonsole (Strang Betreiber-Admin): MFA-Nachweis aus dem ID-Token (amr) an der neuen Sitzung merken.
    # Zitadel: pwd, mfa, otp, u2f, user, hwk, swk – die Bewertung trifft ccm.session_set_mfa (090_admin.sql).
    amr = claims.get("amr")
    if isinstance(amr, list) and amr:
        with db.system() as cur:
            cur.execute("SELECT ccm.session_set_mfa(%s,%s)", (token_hash(tok), [str(x)[:20] for x in amr[:10]]))
    if flow["invite_hash"] and res.get("invite") not in (None, "accepted"):
        # angemeldet (andere Mitgliedschaft), Einladung aber abgelehnt: Grund auf der Landeseite zeigen
        dest = f"{flow['return_to']}?error={res['invite'] if res['invite'] in LOGIN_ERRORS else 'invite_invalid'}"
    else:
        dest = "/" if flow["invite_hash"] else (flow["return_to"] or "/")
    r = RedirectResponse(dest, status_code=302)
    r.delete_cookie(LOGIN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    r.delete_cookie(PENDING_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    _set_cookie(r, COOKIE, tok, SESSION_TTL)
    return r


@app.post("/auth/logout")
def auth_logout(req: Request):
    tok = req.cookies.get(COOKIE)
    if tok:
        with db.system() as cur:
            cur.execute("SELECT ccm.session_end(%s)", (token_hash(tok),))
    r = JSONResponse({"logout_url": oidc.end_session_url()})
    r.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return r


# ---------------------------------------------------------------- Ich, Funktionen
def _org_row(cur, org_id: str) -> dict:
    cur.execute("SELECT o.*, (o.logo_png IS NOT NULL) AS has_logo FROM ccm.orgs o WHERE org_id = %s", (org_id,))
    o = cur.fetchone()
    if not o:
        raise Fail(404, "not_found")
    return o


def _logo_url(o: dict) -> str | None:
    return f"{PUBLIC_URL}/brand/{o['org_id']}/logo.png" if o.get("has_logo") else None


def _org_brief(o: dict) -> dict:
    return {"org_id": o["org_id"], "name": o["name"], "display_name": o["display_name"], "logo_url": _logo_url(o),
            "primary_color": o["primary_color"], "default_locale": o["default_locale"]}


def _features(o: dict, sender_ok: bool) -> dict:
    def f(ok: bool, reason: str | None = None):
        return {"enabled": ok, "reason": None if ok else reason}
    send_ok = o["sending_mode"] != "locked" and o["status"] in ("active", "onboarding") and sender_ok
    send_reason = "sending_locked"
    return {"send": f(send_ok, send_reason), "send_individual": f(send_ok, send_reason),
            "attachments": f(os.environ.get("CCM_ATTACHMENTS", "1") == "1", "attachments_scanner_down"),
            "contacts_import": f(True), "inbox": f(o["inbox_enabled"], "not_available_yet"),
            "marketing": f(bool(o.get("marketing_enabled")) and send_ok, "marketing_requires_consent" if not o.get("marketing_enabled") else send_reason), "templates": f(True), "signatures": f(True)}


@app.get("/api/me")
def me(req: Request):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        o = _org_row(cur, c["org_id"])
        cur.execute("SELECT count(*) AS n FROM ccm.sender_identities WHERE is_default AND domain_status = 'verified'")
        sender_ok = cur.fetchone()["n"] > 0
        cur.execute("SELECT * FROM ccm.my_memberships(%s)", (c["user_id"],))
        ms = cur.fetchall()
        cur.execute("SELECT ccm.my_collection_grants(%s) AS g", (c["org_id"],))
        grants = cur.fetchone()["g"]
    with db.system() as cur:     # Strang Härtung: MFA-Nachweis der Sitzung (amr bei der Anmeldung), nur lesend
        cur.execute("SELECT ccm.hard_session_mfa(%s) AS m", (token_hash(req.cookies.get(COOKIE) or ""),))
        session_mfa = bool(cur.fetchone()["m"])
    return {"collection_grants": grants, "user_id": c["user_id"], "display_name": c["display_name"], "email": c["email"], "locale": c["locale"] or o["default_locale"],
            "org": _org_brief(o), "role": c["role"], "permissions": c["permissions"], "memberships": ms,
            "features": _features(o, sender_ok), "sending_mode": o["sending_mode"], "session_expires_at": c["expires_at"],
            "session_mfa": session_mfa, "identity_account_url": identity_account_url()}


def identity_account_url() -> str | None:
    """Kontoseite der eigenen Anmeldung (2FA, Passkeys, Passwort, Geräte): CCM_IDENTITY_ACCOUNT_URL, sonst Zitadel-Standard unter dem Issuer."""
    u = os.environ.get("CCM_IDENTITY_ACCOUNT_URL", "").strip()
    if u.startswith("https://"):
        return u
    iss = os.environ.get("CCM_OIDC_ISSUER", "").strip().rstrip("/")
    return f"{iss}/ui/console/users/me" if iss.startswith("https://") else None


@app.patch("/api/me/preferences")
def me_prefs(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    if d.get("locale") not in ("en", "de", "vi"):
        raise Fail(422, "invalid", {"fields": {"locale": "invalid"}})
    with db.system() as cur:
        cur.execute("SELECT ccm.set_my_locale(%s,%s)", (c["user_id"], d["locale"]))
    return {"ok": True}


_NAME_PART = re.compile(r"^[^\x00-\x1f\x7f<>]{1,60}$")


@app.put("/api/me/profile")
def me_profile(req: Request, raw: bytes = Depends(raw_body)):
    """Eigenen Namen setzen (Einrichtung). Wird auch in der Anmeldung gesetzt, damit er beim nächsten Login bestehen bleibt."""
    c = ctx(req)
    d = body_json(raw, 2000)
    given, family = (d.get("given_name") or ""), (d.get("family_name") or "")
    errs = {k: "invalid" for k, v in (("given_name", given), ("family_name", family))
            if not isinstance(v, str) or not _NAME_PART.match(v.strip())}
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    given, family = given.strip(), family.strip()
    name = f"{given} {family}"
    with db.system() as cur:
        cur.execute("SELECT ccm.set_my_name(%s,%s)", (c["user_id"], name))
        cur.execute("SELECT issuer, subject FROM ccm.my_identity(%s)", (c["user_id"],))
        ident = cur.fetchone()
    own = ident and ident["issuer"].rstrip("/") == os.environ.get("CCM_OIDC_ISSUER", "").rstrip("/")
    status = zitadel_users.update_name(ident["subject"], given, family) if own else "not_configured"
    return {"ok": True, "display_name": name, "identity": status}


@app.post("/api/session/org")
def switch_org(req: Request, raw: bytes = Depends(raw_body)):
    ctx(req)
    d = body_json(raw)
    with db.system() as cur:
        cur.execute("SELECT ccm.session_switch(%s,%s) AS ok", (token_hash(req.cookies.get(COOKIE)), str(d.get("org_id", ""))))
    return me(req)


# ---------------------------------------------------------------- Kontakte
CONTACT_COLS = ("contact_id, email, first_name, last_name, salutation, organisation, locale, tags, relationship, source, "
                "custom, birthday, position, department, phone, created_at, updated_at, email_norm")   # custom/birthday: 060; position/department/phone: 160
RELATIONSHIPS = {"member", "volunteer", "partner", "participant", "supporter", "other"}


def _contact_out(cur, rows: list[dict], org_id: str) -> list[dict]:
    if not rows:
        return []
    ids = [r["contact_id"] for r in rows]
    cur.execute("""SELECT DISTINCT ON (contact_id) contact_id, status, at FROM ccm.consents
                    WHERE contact_id = ANY(%s) AND purpose = 'marketing' ORDER BY contact_id, at DESC""", (ids,))
    cons = {r["contact_id"]: r for r in cur.fetchall()}
    cur.execute("SELECT email_hash, reason, at FROM ccm.suppressions WHERE scope = 'all' AND email_hash = ANY(%s)",
                ([hashlib.sha256(f"{org_id}:{r['email_norm']}".encode()).digest() for r in rows],))
    sup = {bytes(r["email_hash"]): r for r in cur.fetchall()}
    out = []
    for r in rows:
        h = hashlib.sha256(f"{org_id}:{r['email_norm']}".encode()).digest()
        s, k = sup.get(h), cons.get(r["contact_id"])
        d = {k2: v for k2, v in r.items() if k2 != "email_norm"}
        d["marketing_consent"] = {"status": k["status"] if k else "none", "at": k["at"] if k else None}
        d["suppressed"] = {"reason": s["reason"], "at": s["at"]} if s else None
        out.append(d)
    return out


def _contact_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "email" in d or not partial:
        e = str(d.get("email") or "").strip()
        if not C.valid_email(e):
            errs["email"] = "invalid"
        out["email"], out["email_norm"] = e, e.lower()
    for f, mx in (("first_name", 80), ("last_name", 80), ("salutation", 80), ("organisation", 120), ("locale", 5),
                  ("position", 120), ("department", 120), ("phone", 40)):
        if f in d:
            v = d[f]
            if v is not None and (not isinstance(v, str) or len(v) > mx or any(ord(ch) < 32 or ord(ch) == 127 for ch in v)
                                  or (f == "phone" and v.strip() and not re.fullmatch(r"[0-9+()./ -]+", v.strip()))):
                errs[f] = "invalid"
                continue
            out[f] = (v or "").strip() or None
    if "tags" in d:
        t = d["tags"]
        if not isinstance(t, list) or len(t) > 20 or any(not isinstance(x, str) or len(x) > 40 for x in t):
            errs["tags"] = "invalid"
        else:
            out["tags"] = sorted({x.strip() for x in t if x.strip()})
    if "relationship" in d:
        if d["relationship"] is not None and d["relationship"] not in RELATIONSHIPS:
            errs["relationship"] = "invalid"
        out["relationship"] = d["relationship"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


@app.get("/api/contacts")
def contacts_list(req: Request, q: str = "", tag: str = "", relationship: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    cur_ = dec_cursor(cursor)
    where, args = ["TRUE"], []
    if q:
        where.append("(email_norm LIKE %s OR lower(coalesce(first_name,'') || ' ' || coalesce(last_name,'')) LIKE %s)")
        p = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        args += [p, p]
    if tag:
        where.append("%s = ANY(tags)"); args.append(tag)
    if relationship:
        where.append("relationship = %s"); args.append(relationship)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT count(*) AS n FROM ccm.contacts WHERE {' AND '.join(where)}", args)
        total = cur.fetchone()["n"]
        if cur_:
            where.append("(created_at, contact_id) < (%s, %s::uuid)"); args += list(cur_)
        n = lim(limit)
        cur.execute(f"SELECT {CONTACT_COLS} FROM ccm.contacts WHERE {' AND '.join(where)} ORDER BY created_at DESC, contact_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        items = _contact_out(cur, rows, c["org_id"])
    return {"items": items, "total": total, "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["contact_id"]) if more else None}


@app.get("/api/contacts/suggest")
def contacts_suggest(req: Request, q: str = Query(..., min_length=1, max_length=100)):
    c = ctx(req)
    need(c, "contacts.read")
    p = q.lower().replace("%", "").replace("_", "")[:100] + "%"
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT {CONTACT_COLS} FROM ccm.contacts
                         WHERE email_norm LIKE %s OR lower(coalesce(first_name,'')) LIKE %s OR lower(coalesce(last_name,'')) LIKE %s
                         ORDER BY last_name NULLS LAST, first_name NULLS LAST LIMIT 10""", (p, p, p))
        items = _contact_out(cur, cur.fetchall(), c["org_id"])
    return {"items": [{"contact_id": i["contact_id"], "email": i["email"],
                       "name": " ".join(x for x in (i["first_name"], i["last_name"]) if x) or i["email"],
                       "suppressed": i["suppressed"] is not None} for i in items]}


@app.post("/api/contacts", status_code=201)
def contacts_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    d = _contact_input(body_json(raw), partial=False)
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT contact_id FROM ccm.contacts WHERE email_norm = %s", (d["email_norm"],))
        ex = cur.fetchone()
        if ex:
            raise Fail(409, "contact_exists", {"contact_id": str(ex["contact_id"])})
        quota(cur, c["org_id"], "contacts", 1)
        cols = ["org_id", "created_by", "source"] + list(d)
        cur.execute(f"INSERT INTO ccm.contacts({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {CONTACT_COLS}",
                    [c["org_id"], c["user_id"], "manual"] + list(d.values()))
        out = _contact_out(cur, [cur.fetchone()], c["org_id"])[0]
        audit(cur, c, "contact.created", "contact", str(out["contact_id"]), None, req)
    return out


@app.get("/api/contacts/{contact_id}")
def contacts_get(req: Request, contact_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.read")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {CONTACT_COLS} FROM ccm.contacts WHERE contact_id = %s", (contact_id,))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        return _contact_out(cur, [r], c["org_id"])[0]


@app.patch("/api/contacts/{contact_id}")
def contacts_patch(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    d = _contact_input(body_json(raw), partial=True)
    if not d:
        return contacts_get(req, contact_id)
    with db.tenant(c["org_id"]) as cur:
        sets = ", ".join(f"{k} = %s" for k in d) + ", updated_at = now()"
        cur.execute(f"UPDATE ccm.contacts SET {sets} WHERE contact_id = %s RETURNING {CONTACT_COLS}", list(d.values()) + [contact_id])
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        audit(cur, c, "contact.updated", "contact", str(contact_id), {"fields": sorted(d)}, req)
        return _contact_out(cur, [r], c["org_id"])[0]


@app.delete("/api/contacts/{contact_id}", status_code=204)
def contacts_delete(req: Request, contact_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.delete")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.contacts WHERE contact_id = %s RETURNING contact_id", (contact_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "contact.deleted", "contact", str(contact_id), None, req)
    return Response(status_code=204)


# ---------------------------------------------------------------- Import
IMPORT_COLS = "import_id, status, filename, row_count, columns, suggested_mapping, sample, result"


def _import_custom_aliases(cur) -> dict[str, str]:
    """Spaltennamen -> "custom.<key>" (Schlüssel und Bezeichnungen aktiver Kontaktfelder, Strang Segmente)."""
    cur.execute("SELECT key, label FROM ccm.contact_fields WHERE NOT archived")
    out = {}
    for f in cur.fetchall():
        for name in [f["key"], *(f["label"] or {}).values()]:
            out.setdefault(str(name).strip().lower(), "custom." + f["key"])
    return out


def _import_extras(cur, good: list[dict], errors: list[dict]) -> list[dict]:
    """Geburtstag und Kontaktfelder (custom.<key>) typisiert übernehmen; ungültiger Wert -> Zeile übersprungen (value_invalid)."""
    from .r_segments import coerce_import_value, load_fields, parse_date_text
    fields = load_fields(cur, include_archived=False)
    ok = []
    for r in good:
        custom, bday, bad = {}, None, None
        for target, raw in (r.pop("extra", None) or {}).items():
            try:
                if target == "birthday":
                    bday = parse_date_text(raw) if raw else None
                elif target[7:] in fields:
                    f = fields[target[7:]]
                    v = coerce_import_value(f, csvimport._defuse(raw) if f["type"] == "text" else raw)
                    if v is not None:
                        custom[f["key"]] = v
            except ValueError:
                bad = target
                break
        if bad:
            errors.append({"row": r["_row"], "code": "value_invalid", "field": bad})
            continue
        r["custom"], r["birthday"] = custom, bday
        ok.append(r)
    errors.sort(key=lambda e: e["row"])
    return ok


@app.post("/api/contacts/imports", status_code=201)
def import_upload(req: Request, file: UploadFile = File(...)):
    c = ctx(req)
    need(c, "contacts.import")
    LIMIT.check(f"import:{c['org_id']}", 20, 3600)
    data = file.file.read(csvimport.MAX_BYTES + 1)
    cols, rows = csvimport.parse(data)
    sample = [{k: (v or "")[:100] for k, v in r.items()} for r in rows[:5]]
    name = os.path.basename(file.filename or "contacts.csv")[:200].replace("\r", "").replace("\n", "") or "contacts.csv"
    with db.tenant(c["org_id"]) as cur:
        mapping = csvimport.suggest(cols, _import_custom_aliases(cur))
        cur.execute(f"""INSERT INTO ccm.imports(org_id, created_by, filename, row_count, columns, sample, suggested_mapping, data)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {IMPORT_COLS}""",
                    (c["org_id"], c["user_id"], name, len(rows), json.dumps(cols), json.dumps(sample), json.dumps(mapping), data))
        r = cur.fetchone()
        audit(cur, c, "import.uploaded", "import", str(r["import_id"]), {"rows": len(rows)}, req)
    return r


@app.get("/api/contacts/imports/{import_id}")
def import_get(req: Request, import_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.import")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {IMPORT_COLS} FROM ccm.imports WHERE import_id = %s", (import_id,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@app.delete("/api/contacts/imports/{import_id}", status_code=204)
def import_discard(req: Request, import_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.import")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("UPDATE ccm.imports SET status = 'discarded', data = NULL WHERE import_id = %s AND status = 'uploaded' RETURNING import_id",
                    (import_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
    return Response(status_code=204)


@app.post("/api/contacts/imports/{import_id}/commit")
def import_commit(req: Request, import_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.import")
    d = body_json(raw)
    rel, note = d.get("relationship"), str(d.get("source_note") or "").strip()
    tags = d.get("tags") or []
    if rel not in RELATIONSHIPS or not (3 <= len(note) <= 200) or not isinstance(d.get("mapping"), dict) \
            or not isinstance(tags, list) or len(tags) > 10 or any(not isinstance(t, str) or len(t) > 40 for t in tags):
        raise Fail(422, "invalid", {"fields": {"relationship": "required", "source_note": "required"}})
    update = bool(d.get("update_existing"))
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.imports WHERE import_id = %s FOR UPDATE", (import_id,))
        imp = cur.fetchone()
        if not imp:
            raise Fail(404, "not_found")
        if imp["status"] != "uploaded" or imp["data"] is None:
            raise Fail(409, "import_already_committed")
        mapping = {k: v for k, v in d["mapping"].items() if k in imp["columns"]}
        _, rows = csvimport.parse(bytes(imp["data"]))
        good, errors = csvimport.records(rows, mapping)
        good = _import_extras(cur, good, errors)
        # Kontingent: nur neu anzulegende Adressen zählen
        cur.execute("SELECT count(*) AS n FROM (SELECT DISTINCT unnest(%s::text[]) AS e) x "
                    "WHERE NOT EXISTS (SELECT 1 FROM ccm.contacts k WHERE k.email_norm = x.e)", ([r["email_norm"] for r in good],))
        quota(cur, c["org_id"], "contacts", cur.fetchone()["n"])
        created = updated = unchanged = 0
        for r in good:
            r_tags = sorted(set(r["tags"]) | {t.strip() for t in tags if t.strip()})[:20]
            cur.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, last_name, salutation, organisation, locale,
                                                    tags, relationship, source, source_note, import_id, created_by, custom, birthday, position, department, phone)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'import',%s,%s,%s,%s::jsonb,%s,%s,%s,%s)
                           ON CONFLICT (org_id, email_norm) DO NOTHING RETURNING contact_id""",
                        (c["org_id"], r["email"], r["email_norm"], r.get("first_name") or None, r.get("last_name") or None,
                         r.get("salutation") or None, r.get("organisation") or None, r.get("locale") or None, r_tags, rel, note,
                         import_id, c["user_id"], json.dumps(r.get("custom") or {}), r.get("birthday"),
                         r.get("position") or None, r.get("department") or None, r.get("phone") or None))
            if cur.fetchone():
                created += 1
                continue
            if update:
                # nur leere Felder füllen, Tags ergänzen, Beziehung nur setzen wenn leer
                cur.execute("""UPDATE ccm.contacts SET first_name = coalesce(first_name, %s), last_name = coalesce(last_name, %s),
                                 salutation = coalesce(salutation, %s), organisation = coalesce(organisation, %s),
                                 locale = coalesce(locale, %s), relationship = coalesce(relationship, %s),
                                 tags = coalesce((SELECT (array_agg(DISTINCT t ORDER BY t))[1:20] FROM unnest(tags || %s::text[]) t), '{}'),
                                 custom = %s::jsonb || custom, birthday = coalesce(birthday, %s),
                                 position = coalesce(position, %s), department = coalesce(department, %s),
                                 phone = coalesce(phone, %s),
                                 updated_at = now() WHERE email_norm = %s""",
                            (r.get("first_name") or None, r.get("last_name") or None, r.get("salutation") or None,
                             r.get("organisation") or None, r.get("locale") or None, rel, r_tags, json.dumps(r.get("custom") or {}), r.get("birthday"),
                             r.get("position") or None, r.get("department") or None, r.get("phone") or None, r["email_norm"]))
                updated += 1
            else:
                unchanged += 1
        result = {"created": created, "updated": updated, "unchanged": unchanged, "skipped": len(errors), "errors": errors[:100]}
        cur.execute(f"""UPDATE ccm.imports SET status = 'committed', data = NULL, result = %s, committed_at = now()
                        WHERE import_id = %s RETURNING {IMPORT_COLS}""", (json.dumps(result), import_id))
        out = cur.fetchone()
        audit(cur, c, "import.committed", "import", str(import_id),
              {"created": created, "updated": updated, "skipped": len(errors), "relationship": rel, "source_note": note}, req)
    return out


# ---------------------------------------------------------------- Anhänge
ATT_COLS = "attachment_id, filename, content_type, size, scan_status"


@app.post("/api/attachments", status_code=201)
def att_upload(req: Request, file: UploadFile = File(...)):
    c = ctx(req)
    need(c, "messages.write")
    if os.environ.get("CCM_ATTACHMENTS", "1") != "1":
        raise Fail(503, "attachments_unavailable")
    LIMIT.check(f"upload:{c['user_id']}", 60, 3600)
    name = os.path.basename((file.filename or "").replace("\\", "/")).replace("\r", "").replace("\n", "").strip()[:200]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if not name or ext not in ALLOWED_EXT:
        raise Fail(415, "file_type_not_allowed")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT max_attachment_bytes FROM ccm.org_limits")
        maxb = cur.fetchone()["max_attachment_bytes"]
        cur.execute("SELECT ccm.attachment_ext_allowed(%s, %s) AS ok", (c["org_id"], ext))   # org_security.attachment_policy (170)
        if not cur.fetchone()["ok"]:
            raise Fail(415, "file_type_blocked_by_policy")
    data = file.file.read(maxb + 1)
    if len(data) > maxb:
        raise Fail(413, "file_too_large")
    if not data:
        raise Fail(422, "invalid")
    if ext in MAGIC and not any(data.startswith(m) for m in MAGIC[ext]):
        raise Fail(415, "file_type_not_allowed")
    if ext == "webp" and data[8:12] != b"WEBP":
        raise Fail(415, "file_type_not_allowed")
    if ext in TEXT_EXT:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise Fail(415, "file_type_not_allowed") from None
    with db.tenant(c["org_id"]) as cur:
        quota(cur, c["org_id"], "storage_bytes", len(data))
        cur.execute(f"""INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, data)
                        VALUES (%s,'out',%s,%s,%s,%s,%s,%s) RETURNING {ATT_COLS}""",
                    (c["org_id"], c["user_id"], name, ALLOWED_EXT[ext], len(data), hashlib.sha256(data).digest(), data))
        return cur.fetchone()


@app.get("/api/attachments/{attachment_id}")
def att_get(req: Request, attachment_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {ATT_COLS} FROM ccm.attachments WHERE attachment_id = %s", (attachment_id,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@app.delete("/api/attachments/{attachment_id}", status_code=204)
def att_delete(req: Request, attachment_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("""DELETE FROM ccm.attachments a WHERE attachment_id = %s AND direction = 'out' AND NOT EXISTS (
                         SELECT 1 FROM ccm.message_attachments ma JOIN ccm.messages m USING (message_id)
                          WHERE ma.attachment_id = a.attachment_id AND m.state <> 'draft') RETURNING attachment_id""", (attachment_id,))
        if not cur.fetchone():
            raise Fail(409, "attachment_in_use")
    return Response(status_code=204)


@app.get("/api/attachments/{attachment_id}/download")
def att_download(req: Request, attachment_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT filename, content_type, data, scan_status FROM ccm.attachments WHERE attachment_id = %s", (attachment_id,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    if r["scan_status"] != "clean":
        raise Fail(409, "attachment_not_clean")
    return Response(bytes(r["data"]), media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(r['filename'])}"})


# ---------------------------------------------------------------- Nachrichten
MSG_COLS = ("message_id, version, mode, classification, declaration_regular, state, subject, body_html, to_addrs, cc_addrs, bcc_addrs, "
            "recipient_contact_ids, recipient_tags, conversation_id, created_by, created_at, updated_at, queued_at")
FOLDERS = {"drafts": ("draft",), "outbox": ("queued", "sending"), "sent": ("sent", "partially_failed"), "failed": ("failed", "cancelled")}


def _msg_out(cur, m: dict) -> dict:
    cur.execute(f"""SELECT a.{', a.'.join(ATT_COLS.split(', '))} FROM ccm.message_attachments ma
                     JOIN ccm.attachments a USING (attachment_id) WHERE ma.message_id = %s ORDER BY ma.position""", (m["message_id"],))
    atts = cur.fetchall()
    cur.execute("SELECT status, count(*) AS n FROM ccm.message_recipients WHERE message_id = %s GROUP BY status", (m["message_id"],))
    by = {r["status"]: r["n"] for r in cur.fetchall()}
    resolved = None
    if m["mode"] == "individual":
        cur.execute("""SELECT count(*) AS n FROM ccm.contacts WHERE contact_id = ANY(%s) OR tags && %s""",
                    (m["recipient_contact_ids"], m["recipient_tags"]))
        resolved = cur.fetchone()["n"]
    return {"message_id": m["message_id"], "version": m["version"], "mode": m["mode"], "classification": m["classification"],
            "declaration_regular": m["declaration_regular"], "state": m["state"], "subject": m["subject"], "body_html": m["body_html"],
            "to": m["to_addrs"], "cc": m["cc_addrs"], "bcc": m["bcc_addrs"],
            "recipients": {"contact_ids": [str(x) for x in m["recipient_contact_ids"]], "tags": m["recipient_tags"], "resolved_count": resolved},
            "attachments": atts, "conversation_id": m["conversation_id"], "created_by": str(m["created_by"]),
            "created_at": m["created_at"], "updated_at": m["updated_at"], "queued_at": m["queued_at"],
            "stats": {"total": sum(by.values()), "by_status": by}}


def _load_msg(cur, message_id, lock: bool = False) -> dict:
    # Hüllen endgültig gelöschter Nachrichten (mailbox_folder 'deleted') gibt es für die API nicht
    cur.execute(f"SELECT {MSG_COLS} FROM ccm.messages WHERE message_id = %s AND mailbox_folder <> 'deleted'"
                f"{' FOR UPDATE' if lock else ''}", (message_id,))
    m = cur.fetchone()
    if not m:
        raise Fail(404, "not_found")
    return m


@app.get("/api/messages")
def messages_list(req: Request, folder: str = "sent", q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "messages.read")
    if folder not in FOLDERS:
        raise Fail(422, "invalid")
    where, args = ["state = ANY(%s)", "mailbox_folder = 'main'"], [list(FOLDERS[folder])]   # Papierkorb: /api/mailbox/messages?folder=trash
    if q:
        where.append("lower(subject) LIKE %s"); args.append("%" + q.lower().replace("%", "").replace("_", "")[:100] + "%")
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, message_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT m.message_id, m.mode, m.classification, m.state, m.subject, m.updated_at, m.to_addrs, m.recipient_contact_ids,
                               m.recipient_tags,
                               (SELECT count(*) FROM ccm.message_recipients r WHERE r.message_id = m.message_id AND r.status <> 'suppressed') AS total,
                               (SELECT count(*) FROM ccm.message_recipients r WHERE r.message_id = m.message_id AND r.status = 'delivered') AS delivered,
                               (SELECT count(*) FROM ccm.message_recipients r WHERE r.message_id = m.message_id
                                   AND r.status IN ('bounced','complained','failed','unknown')) AS problems
                          FROM ccm.messages m WHERE {' AND '.join(where)} ORDER BY updated_at DESC, message_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    items = []
    for r in rows:
        if r["mode"] == "conversation":
            names = [a.get("name") or a["email"] for a in r["to_addrs"]]
            summary = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
        else:
            summary = f"{r['total'] or len(r['recipient_contact_ids'])} contacts" if r["state"] != "draft" else \
                f"{len(r['recipient_contact_ids'])} contacts" + (f", tags: {', '.join(r['recipient_tags'])}" if r["recipient_tags"] else "")
        items.append({"message_id": r["message_id"], "mode": r["mode"], "classification": r["classification"], "state": r["state"],
                      "subject": r["subject"], "recipient_summary": summary, "total": r["total"], "delivered": r["delivered"],
                      "problems": r["problems"], "updated_at": r["updated_at"]})
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["message_id"]) if more else None}


@app.post("/api/messages", status_code=201)
def messages_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw)
    mode = d.get("mode")
    if mode not in ("conversation", "individual"):
        raise Fail(422, "invalid", {"fields": {"mode": "invalid"}})
    if mode == "individual":
        need(c, "messages.send_individual")
    LIMIT.check(f"draft:{c['user_id']}", 200, 3600)
    with db.tenant(c["org_id"]) as cur:
        if d.get("reply_to_conversation_id"):
            need(c, "inbox.write")
            if mode != "conversation":
                raise Fail(422, "invalid", {"fields": {"mode": "reply_requires_conversation"}})
            try:
                conv = str(uuid.UUID(str(d["reply_to_conversation_id"])))
            except ValueError:
                raise Fail(422, "invalid") from None
            return _msg_out(cur, _reply_draft(cur, c, conv))
        cur.execute(f"INSERT INTO ccm.messages(org_id, created_by, mode) VALUES (%s,%s,%s) RETURNING {MSG_COLS}", (c["org_id"], c["user_id"], mode))
        return _msg_out(cur, cur.fetchone())


@app.get("/api/messages/{message_id}")
def messages_get(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        return _msg_out(cur, _load_msg(cur, message_id))


@app.patch("/api/messages/{message_id}")
def messages_patch(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    with db.tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id, lock=True)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        if m["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        # Zusammenarbeit (docs/patches/collab-send-approval.patch): fremde Entwürfe nur, wenn geteilt; fremde Sperre -> 409
        from .r_collab import draft_edit_guard
        draft_edit_guard(cur, c, m)
        sets: dict = {"last_edited_by": c["user_id"]}
        if "classification" in d:
            if d["classification"] not in (None, "regular", "marketing"):
                raise Fail(422, "invalid", {"fields": {"classification": "invalid"}})
            sets["classification"] = d["classification"]
            if d["classification"] != m["classification"]:
                sets["declaration_regular"], sets["declared_by"], sets["declared_at"] = False, None, None
        if "declaration_regular" in d:
            ok = bool(d["declaration_regular"]) and (sets.get("classification", m["classification"]) == "regular")
            sets["declaration_regular"] = ok
            sets["declared_by"], sets["declared_at"] = (c["user_id"], datetime.now(timezone.utc)) if ok else (None, None)
        if "subject" in d:
            try:
                sets["subject"] = C.safe_header(str(d["subject"] or ""), 250)
            except ValueError:
                raise Fail(422, "invalid", {"fields": {"subject": "invalid"}}) from None
        if "body_html" in d:
            raw = str(d["body_html"] or "")
            if len(raw) > 200_000:
                raise Fail(422, "invalid", {"fields": {"body_html": "too_long"}})
            sets["body_html"] = C.clean_html(raw)
        if m["mode"] == "conversation":
            for f, col in (("to", "to_addrs"), ("cc", "cc_addrs"), ("bcc", "bcc_addrs")):
                if f in d:
                    sets[col] = json.dumps(addr_list(d[f], f))
            if any(k in d for k in ("recipients",)):
                raise Fail(422, "invalid", {"fields": {"recipients": "conversation_uses_to_cc_bcc"}})
            if C.placeholders_used(sets.get("subject", m["subject"]), sets.get("body_html", m["body_html"])) & set(C.PLACEHOLDERS):
                pass   # Platzhalter in Unterhaltungen bleiben als Text stehen; /check warnt
        else:
            if any(k in d for k in ("to", "cc", "bcc")):
                raise Fail(422, "invalid", {"fields": {"to": "individual_uses_recipients"}})
            if "recipients" in d:
                r = d["recipients"] or {}
                ids, tags = r.get("contact_ids") or [], r.get("tags") or []
                if not isinstance(ids, list) or len(ids) > 5000 or not isinstance(tags, list) or len(tags) > 20:
                    raise Fail(422, "invalid", {"fields": {"recipients": "invalid"}})
                try:
                    sets["recipient_contact_ids"] = [str(uuid.UUID(str(x))) for x in ids]
                except ValueError:
                    raise Fail(422, "invalid", {"fields": {"recipients": "invalid"}}) from None
                sets["recipient_tags"] = [str(t)[:40] for t in tags]
        if "attachment_ids" in d:
            ids = d["attachment_ids"] or []
            if not isinstance(ids, list) or len(ids) > 10:
                raise Fail(422, "invalid", {"fields": {"attachment_ids": "invalid"}})
            try:
                ids = [str(uuid.UUID(str(x))) for x in ids]
            except ValueError:
                raise Fail(422, "invalid", {"fields": {"attachment_ids": "invalid"}}) from None
            cur.execute("SELECT attachment_id FROM ccm.attachments WHERE attachment_id = ANY(%s::uuid[]) AND direction = 'out'", (ids,))
            found = {str(r["attachment_id"]) for r in cur.fetchall()}
            if found != set(ids):
                raise Fail(422, "invalid", {"fields": {"attachment_ids": "not_found"}})
            cur.execute("DELETE FROM ccm.message_attachments WHERE message_id = %s", (message_id,))
            for i, a in enumerate(ids):
                cur.execute("INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                            (c["org_id"], message_id, a, i))
        if sets.get("classification") == "marketing" or "declaration_regular" in sets:
            pass
        assign = ", ".join(f"{k} = %s" for k in sets)
        cur.execute(f"""UPDATE ccm.messages SET {assign + ', ' if assign else ''}version = version + 1, updated_at = now()
                        WHERE message_id = %s RETURNING {MSG_COLS}""", list(sets.values()) + [message_id])
        return _msg_out(cur, cur.fetchone())


@app.delete("/api/messages/{message_id}", status_code=204)
def messages_delete(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.messages WHERE message_id = %s AND state = 'draft' RETURNING message_id", (message_id,))
        if not cur.fetchone():
            raise Fail(409, "not_a_draft")
    return Response(status_code=204)


def _with_custom(cur, rows: list[dict]) -> list[dict]:
    """Werte der Kontaktfelder (contacts.custom) für Platzhalter {{custom.<key>}} ergänzen (Strang Segmente)."""
    ids = [r["contact_id"] for r in rows if r.get("contact_id")]
    if not ids:
        return rows
    cur.execute("SELECT contact_id, custom FROM ccm.contacts WHERE contact_id = ANY(%s::uuid[])", (ids,))
    vals = {r["contact_id"]: r["custom"] for r in cur.fetchall()}
    return [{**r, "custom": vals.get(r.get("contact_id")) or {}} for r in rows]


def _check(cur, c: dict, m: dict) -> dict:
    """Vorabprüfung für die Oberfläche. Maßgeblich bleibt ccm.enqueue_message (prüft alles erneut, atomar)."""
    o = _org_row(cur, c["org_id"])
    cur.execute("SELECT * FROM ccm.org_limits")
    lmt = cur.fetchone()
    cur.execute("SELECT * FROM ccm.effective_limits(%s)", (c["org_id"],))
    eff = cur.fetchone()
    cur.execute("SELECT * FROM ccm.resolve_recipients(%s,%s)", (c["org_id"], m["message_id"]))
    rc = cur.fetchall()
    deliver = [r for r in rc if not r["suppressed"]]
    blockers, warnings = [], []

    def b(code, items=None):
        blockers.append({"code": code, "count": len(items) if items is not None else 0,
                         "sample": [i["email"] for i in (items or [])][:5]})

    def w(code, items=None, count=None):
        warnings.append({"code": code, "count": count if count is not None else (len(items) if items else 0),
                         "sample": [i["email"] for i in (items or [])][:5]})

    if "messages.send" not in c["permissions"] or (m["mode"] == "individual" and "messages.send_individual" not in c["permissions"]):
        b("permission_missing")
    if o["status"] not in ("active", "onboarding") or lmt["paused_reason"]:
        b("org_paused")
    if o["sending_mode"] == "locked":
        b("sending_locked")
    if not m["classification"]:
        b("classification_required")
    elif m["classification"] == "marketing":
        b("marketing_locked")
    if m["mode"] == "individual" and m["classification"] == "regular" and not m["declaration_regular"]:
        b("declaration_required")
    if not m["subject"].strip():
        b("subject_required")
    if not C.html_to_text(m["body_html"]).strip():
        b("body_required")
    if not deliver:
        b("no_recipients")
    if m["mode"] == "conversation" and len(rc) > lmt["max_conversation_recipients"] or \
            m["mode"] == "individual" and len(deliver) > lmt["max_individual_recipients"]:
        b("too_many_recipients")
    if m["mode"] == "individual" and m["classification"] == "regular":
        norel = [r for r in deliver if not r["relationship"]]
        if norel:
            b("relationship_missing", norel)
        if len(deliver) > lmt["owner_review_threshold"] and c["role"] not in ("owner", "admin"):
            b("permission_missing")
    if o["sending_mode"] == "internal_only":
        notest = [r for r in deliver if not r["test_allowed"]]
        if notest:
            b("recipient_not_allowed_in_test_mode", notest)
    cur.execute("""SELECT a.scan_status, a.size FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
                    WHERE ma.message_id = %s""", (m["message_id"],))
    atts = cur.fetchall()
    if any(a["scan_status"] == "pending" for a in atts):
        b("attachment_pending")
    if any(a["scan_status"] in ("infected", "error") for a in atts):
        b("attachment_infected")
    if sum(a["size"] for a in atts) > lmt["max_attachment_bytes"]:
        b("attachments_too_large")
    if deliver and (eff["used_today"] + len(deliver) > eff["daily_cap"] or eff["used_month"] + len(deliver) > eff["monthly_cap"]):
        b("limit_reached")
    # Warnungen
    sup = [r for r in rc if r["suppressed"]]
    if sup:
        w("suppressed_recipients_skipped", sup)
    if m["mode"] == "individual":
        missing = [r for r in _with_custom(cur, deliver) if C.missing_values([m["subject"], m["body_html"]], C.values_for(r, o["display_name"]))]
        if missing:
            w("placeholder_missing_values", missing)
    elif any(C.is_placeholder(p) for p in C.placeholders_used(m["subject"], m["body_html"])):
        w("placeholder_missing_values", count=0)     # Unterhaltung: Platzhalter werden nicht ersetzt
    if m["classification"] == "regular" and C.PROMO.search(C.html_to_text(m["body_html"]) + " " + m["subject"]):
        w("promotional_wording")
    if len(deliver) > 100:
        w("large_send", count=len(deliver))
    if m["mode"] == "conversation":
        raw = len(m["to_addrs"]) + len(m["cc_addrs"]) + len(m["bcc_addrs"])
        if raw > len(rc):
            w("duplicate_recipients_removed", count=raw - len(rc))
    remaining = max(min(eff["daily_cap"] - eff["used_today"], eff["monthly_cap"] - eff["used_month"]), 0)
    hourly = eff["hourly_cap"] or 600
    return {"version": m["version"], "recipient_count": len(deliver), "classification": m["classification"],
            "blockers": blockers, "warnings": warnings, "remaining_today": remaining,
            "estimated_minutes": max(1, -(-len(deliver) // hourly) * 60 if len(deliver) > hourly else 1)}


@app.post("/api/messages/{message_id}/check")
def messages_check(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        return _check(cur, c, _load_msg(cur, message_id))


@app.post("/api/messages/{message_id}/preview")
def messages_preview(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "messages.read")
    d = body_json(raw)
    with db.tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id)
        o = _org_row(cur, c["org_id"])
        rc = []
        if m["mode"] == "individual":
            cur.execute("SELECT * FROM ccm.resolve_recipients(%s,%s) WHERE NOT suppressed ORDER BY email_norm", (c["org_id"], message_id))
            rc = _with_custom(cur, cur.fetchall())
    idx = max(0, int(d.get("recipient_index") or 0))
    r = rc[min(idx, len(rc) - 1)] if rc else {}
    vals = C.values_for(r, o["display_name"]) if m["mode"] == "individual" else {}
    subject = C.fill(m["subject"], vals, escape=False) if vals else m["subject"]
    body = C.fill(m["body_html"], vals, escape=True) if vals else m["body_html"]
    return {"subject": subject, "html": C.layout(o, body, _logo_url(o)), "text": C.html_to_text(body) + C.text_footer(o),
            "recipient": r.get("email"), "missing_fields": C.missing_values([m["subject"], m["body_html"]], vals) if vals else []}


@app.post("/api/messages/{message_id}/send", status_code=202)
def messages_send(req: Request, message_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"), raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "messages.send")
    try:
        idem = uuid.UUID(idempotency_key)
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"Idempotency-Key": "uuid_required"}}) from None
    d = body_json(raw)
    conf = d.get("confirm") or {}
    if not isinstance(conf.get("version"), int) or not isinstance(conf.get("recipient_count"), int) \
            or conf.get("classification") not in ("regular", "marketing"):
        raise Fail(422, "invalid", {"fields": {"confirm": "required"}})
    accepted = set(conf.get("accept_warnings") or [])
    fp = fingerprint(str(message_id), conf["version"], conf["recipient_count"], conf["classification"], sorted(accepted))
    with db.tenant(c["org_id"]) as cur:
        m = _load_msg(cur, message_id)
        if m["state"] == "draft":
            chk = _check(cur, c, m)
            if chk["blockers"]:
                raise Fail(422, "send_blocked", {"blockers": chk["blockers"]})
            open_w = {w_["code"] for w_ in chk["warnings"]} - accepted
            if open_w:
                raise Fail(409, "confirm_mismatch", {"unaccepted_warnings": sorted(open_w)})
            # Freigabeprozess (Strang Zusammenarbeit): verlangt die Organisation eine Freigabe, entsteht eine Anfrage statt
            # des Versands (gleicher Idempotency-Key = gleiche Anfrage). Versand erst bei Freigabe über ccm.enqueue_message.
            from .r_collab import approval_gate
            pend = approval_gate(cur, c, m, idem, conf, sorted(accepted), fp, req)
            if pend:
                return JSONResponse(pend, status_code=202)
        # ccm.msgx_enqueue (180): ruft ccm.enqueue_message (bzw. _at bei geplantem Versand aus den Optionen) und setzt die
        # Rückrufzeit („Senden rückgängig“); alle Prüfungen, Limits und die Idempotenz bleiben in ccm.enqueue_message.
        cur.execute("SELECT ccm.msgx_enqueue(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], message_id, idem, conf["version"], conf["recipient_count"], conf["classification"],
                     fp, ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"] or {}
        return {**_msg_out(cur, _load_msg(cur, message_id)), "undo_until": r.get("undo_until"),
                "scheduled_for": r.get("scheduled_for") or r.get("send_at")}


@app.post("/api/messages/{message_id}/cancel")
def messages_cancel(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.send")
    with db.tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        cur.execute("SELECT ccm.cancel_message(%s,%s,%s) AS n", (c["org_id"], c["user_id"], message_id))
        cur.fetchone()
        return _msg_out(cur, _load_msg(cur, message_id))


@app.get("/api/messages/{message_id}/recipients")
def messages_recipients(req: Request, message_id: uuid.UUID, status: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "messages.read")
    n = lim(limit)
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    with db.tenant(c["org_id"]) as cur:
        _load_msg(cur, message_id)
        where, args = ["r.message_id = %s"], [message_id]
        if status:
            where.append("r.status = %s"); args.append(status)
        cur.execute(f"""SELECT r.email, r.name, r.role, r.status, r.detail, j.provider_email_id FROM ccm.message_recipients r
                         JOIN ccm.send_jobs j USING (job_id) WHERE {' AND '.join(where)} ORDER BY r.email_norm LIMIT %s OFFSET %s""",
                    args + [n + 1, offset])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        ids = list({r["provider_email_id"] for r in rows if r["provider_email_id"]})
        ev = defaultdict(list)
        if ids:
            cur.execute("SELECT * FROM ccm.message_events(%s,%s)", (c["org_id"], ids))
            for e in cur.fetchall():
                ev[e["provider_email_id"]].append(e)
    mapping = {"email.sent": "sent", "email.delivered": "delivered", "email.delivery_delayed": "delayed", "email.bounced": "bounced",
               "email.complained": "complained", "email.failed": "failed", "email.suppressed": "suppressed"}
    items = []
    for r in rows:
        events = [{"type": mapping[e["type"]], "at": e["occurred_at"]} for e in ev.get(r["provider_email_id"], [])
                  if e["type"] in mapping and (not e["recipients"] or r["email"].lower() in e["recipients"])]
        items.append({"email": r["email"], "name": r["name"], "role": r["role"], "status": r["status"], "detail": r["detail"], "events": events})
    return {"items": items, "next_cursor": str(offset + n) if more else None}


# ---------------------------------------------------------------- Posteingang (folgt)
def _inbox_on(cur, org_id: str):
    cur.execute("SELECT inbox_enabled FROM ccm.orgs WHERE org_id = %s", (org_id,))
    r = cur.fetchone()
    if not r or not r["inbox_enabled"]:
        raise Fail(403, "not_available_yet")


CONV_COLS = ("conversation_id, subject, participants, last_from, snippet, unread, has_attachments, folder, last_message_at, message_count")


@app.get("/api/conversations")
def conversations_list(req: Request, folder: str = "inbox", unread: bool | None = None, q: str = "", limit: int = 50,
                       cursor: str | None = None):
    c = ctx(req)
    need(c, "inbox.read")
    if folder not in ("inbox", "archive", "spam"):
        raise Fail(422, "invalid")
    where, args = ["folder = %s"], [folder]
    if unread is not None:
        where.append("unread = %s"); args.append(unread)
    if q:
        pat = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        where.append("(lower(subject) LIKE %s OR lower(last_from) LIKE %s OR EXISTS (SELECT 1 FROM unnest(participants) p WHERE p LIKE %s))")
        args += [pat, pat, pat]
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(last_message_at, conversation_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute(f"SELECT {CONV_COLS} FROM ccm.conversations WHERE {' AND '.join(where)} "
                    "ORDER BY last_message_at DESC, conversation_id DESC LIMIT %s", args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": rows, "next_cursor": enc_cursor(rows[-1]["last_message_at"], rows[-1]["conversation_id"]) if more else None}


@app.get("/api/conversations/{conversation_id}")
def conversations_get(req: Request, conversation_id: uuid.UUID):
    c = ctx(req)
    need(c, "inbox.read")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute("SELECT conversation_id, subject, folder FROM ccm.conversations WHERE conversation_id = %s", (conversation_id,))
        conv = cur.fetchone()
        if not conv:
            raise Fail(404, "not_found")
        cur.execute("""SELECT inbound_id, from_email, from_name, to_addrs, cc_addrs, received_at, body_text, auth FROM ccm.inbound_messages
                        WHERE conversation_id = %s AND fetch_status = 'fetched' ORDER BY received_at LIMIT 500""", (conversation_id,))
        ins = cur.fetchall()
        cur.execute(f"""SELECT ia.inbound_id, a.{', a.'.join(ATT_COLS.split(', '))} FROM ccm.inbound_attachments ia
                         JOIN ccm.attachments a USING (attachment_id) WHERE ia.inbound_id = ANY(%s) ORDER BY ia.position""",
                    ([r["inbound_id"] for r in ins],))
        in_atts: dict = {}
        for a in cur.fetchall():
            in_atts.setdefault(a.pop("inbound_id"), []).append(a)
        cur.execute("""SELECT m.message_id, m.to_addrs, m.cc_addrs, m.body_html, coalesce(m.queued_at, m.updated_at) AS at, m.state,
                              s.from_name, s.from_email,
                              (SELECT r.status FROM ccm.message_recipients r WHERE r.message_id = m.message_id
                                ORDER BY ccm.status_rank(r.status) DESC LIMIT 1) AS status
                         FROM ccm.messages m LEFT JOIN ccm.sender_identities s USING (sender_id)
                        WHERE m.conversation_id = %s AND m.state <> 'draft' ORDER BY 5 LIMIT 500""", (conversation_id,))
        outs = cur.fetchall()
    items = [{"direction": "in", "id": r["inbound_id"], "from": {"email": r["from_email"], "name": r["from_name"]},
              "to": r["to_addrs"], "cc": r["cc_addrs"], "at": r["received_at"], "snippet": C.snippet(r["body_text"] or ""),
              "attachments": in_atts.get(r["inbound_id"], []), "status": None, "auth": r["auth"]} for r in ins]
    items += [{"direction": "out", "id": r["message_id"], "from": {"email": r["from_email"], "name": r["from_name"]},
               "to": r["to_addrs"], "cc": r["cc_addrs"], "at": r["at"], "snippet": C.snippet(C.html_to_text(r["body_html"])),
               "attachments": [], "status": r["status"] or r["state"], "auth": None} for r in outs]
    items.sort(key=lambda x: x["at"])
    return {**conv, "items": items}


@app.patch("/api/conversations/{conversation_id}")
def conversations_patch(req: Request, conversation_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "inbox.write")
    d = body_json(raw, 1000)
    sets: dict = {}
    if "read" in d:
        if not isinstance(d["read"], bool):
            raise Fail(422, "invalid", {"fields": {"read": "invalid"}})
        sets["unread"] = not d["read"]
    if "folder" in d:
        if d["folder"] not in ("inbox", "archive", "spam"):
            raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
        sets["folder"] = d["folder"]
    if not sets:
        raise Fail(422, "invalid")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute(f"UPDATE ccm.conversations SET {', '.join(f'{k} = %s' for k in sets)} WHERE conversation_id = %s RETURNING {CONV_COLS}",
                    list(sets.values()) + [conversation_id])
        row = cur.fetchone()
        if not row:
            raise Fail(404, "not_found")
        if "folder" in sets:
            audit(cur, c, "conversation.moved", "conversation", str(conversation_id), {"folder": sets["folder"]}, req)
    return row


@app.get("/api/inbound/{inbound_id}/body")
def inbound_body(req: Request, inbound_id: uuid.UUID, remote_images: int = 0):
    c = ctx(req)
    need(c, "inbox.read")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute("SELECT body_html, body_text FROM ccm.inbound_messages WHERE inbound_id = %s AND fetch_status = 'fetched'", (inbound_id,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    h = r["body_html"] or ""
    blocked = 0
    if remote_images != 1:
        h, blocked = C.block_images(h)
    return {"html": h, "text": r["body_text"] or "", "remote_images_blocked": blocked}


def _reply_draft(cur, c: dict, conversation_id: str) -> dict:
    """Antwortentwurf: an den Absender der letzten eingegangenen Mail, Betreff Re:, Kopfzeilen für die Zuordnung."""
    _inbox_on(cur, c["org_id"])
    cur.execute("""SELECT i.from_email, i.from_name, i.subject, i.message_id_hdr, i.references_hdr FROM ccm.inbound_messages i
                    WHERE i.conversation_id = %s AND i.fetch_status = 'fetched' ORDER BY i.received_at DESC LIMIT 1""", (conversation_id,))
    last = cur.fetchone()
    if not last or not C.valid_email(last["from_email"]):
        raise Fail(404, "not_found")
    ids = C.msgids(" ".join(x for x in (last["references_hdr"], last["message_id_hdr"]) if x))
    refs = " ".join(ids[-8:]) or None
    irt = last["message_id_hdr"] if last["message_id_hdr"] and C.msgids(last["message_id_hdr"]) == [last["message_id_hdr"]] else None
    cur.execute(f"""INSERT INTO ccm.messages(org_id, created_by, mode, subject, to_addrs, conversation_id, in_reply_to, references_hdr)
                    VALUES (%s,%s,'conversation',%s,%s,%s,%s,%s) RETURNING {MSG_COLS}""",
                (c["org_id"], c["user_id"], C.reply_subject(last["subject"]),
                 json.dumps([{"email": last["from_email"], "name": last["from_name"], "contact_id": None}]),
                 conversation_id, irt, refs))
    return cur.fetchone()


# ---------------------------------------------------------------- Organisation
@app.get("/api/org")
def org_get(req: Request):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        o = _org_row(cur, c["org_id"])
        cur.execute("SELECT from_name, from_email, reply_to, domain_status FROM ccm.sender_identities WHERE is_default")
        s = cur.fetchone()
        cur.execute("SELECT * FROM ccm.org_limits")
        lmt = cur.fetchone()
        cur.execute("SELECT * FROM ccm.effective_limits(%s)", (c["org_id"],))
        eff = cur.fetchone()
    out = _org_brief(o)
    out.update({"status": o["status"], "sender": s, "footer_text": o["footer_text"], "plan": o["plan_id"],
                "limits": {"max_conversation_recipients": lmt["max_conversation_recipients"],
                           "max_individual_recipients": lmt["max_individual_recipients"], "daily_cap": eff["daily_cap"],
                           "monthly_cap": eff["monthly_cap"], "hourly_cap": eff["hourly_cap"],
                           "max_attachment_bytes": lmt["max_attachment_bytes"]}})
    return out


@app.patch("/api/org")
def org_patch(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw)
    sets, errs = {}, {}
    if "display_name" in d:
        v = str(d["display_name"] or "").strip()
        if not 1 <= len(v) <= 80:
            errs["display_name"] = "invalid"
        sets["display_name"] = v
    if "primary_color" in d:
        v = str(d["primary_color"] or "")
        if not (len(v) == 7 and v[0] == "#" and all(ch in "0123456789abcdefABCDEF" for ch in v[1:])):
            errs["primary_color"] = "invalid"
        sets["primary_color"] = v
    if "default_locale" in d:
        if d["default_locale"] not in ("en", "de", "vi"):
            errs["default_locale"] = "invalid"
        sets["default_locale"] = d["default_locale"]
    if "footer_text" in d:
        v = str(d["footer_text"] or "")
        if len(v) > 1000:
            errs["footer_text"] = "invalid"
        sets["footer_text"] = v or None
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    if sets:
        with db.tenant(c["org_id"]) as cur:
            cur.execute(f"UPDATE ccm.orgs SET {', '.join(f'{k} = %s' for k in sets)} WHERE org_id = %s",
                        list(sets.values()) + [c["org_id"]])
            audit(cur, c, "org.settings", "org", c["org_id"], {"fields": sorted(sets)}, req)
    return org_get(req)


@app.put("/api/org/logo")
def org_logo(req: Request, file: UploadFile = File(...)):
    c = ctx(req)
    need(c, "org.settings")
    data = file.file.read(524289)
    if len(data) > 524288:
        raise Fail(413, "file_too_large")
    # nur PNG, JPEG, WebP nach Signatur (kein SVG: Skripte/externe Verweise); danach immer neu als PNG kodiert
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")
            or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
        raise Fail(415, "file_type_not_allowed")
    from PIL import Image  # neu kodieren: entfernt Metadaten und alles, was kein Bild ist
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ("PNG", "JPEG", "WEBP"):
            raise Fail(415, "file_type_not_allowed")
        img.thumbnail((600, 200))
        buf = io.BytesIO()
        img.convert("RGBA").save(buf, "PNG", optimize=True)
    except Fail:
        raise
    except Exception:  # noqa: BLE001
        raise Fail(415, "file_type_not_allowed") from None
    with db.tenant(c["org_id"]) as cur:
        cur.execute("UPDATE ccm.orgs SET logo_png = %s WHERE org_id = %s", (buf.getvalue(), c["org_id"]))
        audit(cur, c, "org.logo", "org", c["org_id"], None, req)
    return org_get(req)


@app.get("/brand/{org_id}/logo.png")
def org_logo_public(org_id: str):
    if not (2 <= len(org_id) <= 40) or not all(ch.isalnum() or ch == "-" for ch in org_id):
        raise Fail(404, "not_found")
    with db.tenant(org_id) as cur:
        cur.execute("SELECT logo_png FROM ccm.orgs WHERE org_id = %s AND status <> 'ended'", (org_id,))
        r = cur.fetchone()
    if not r or r["logo_png"] is None:
        raise Fail(404, "not_found")
    resp = Response(bytes(r["logo_png"]), media_type="image/png")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.get("/api/org/members")
def org_members(req: Request):
    c = ctx(req)
    need(c, "org.members")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.org_members(%s)", (c["org_id"],))
        rows = cur.fetchall()
    return {"items": [dict(r, email=r["email"], is_me=str(r["user_id"]) == str(c["user_id"])) for r in rows]}


@app.get("/api/org/usage")
def org_usage(req: Request):
    c = ctx(req)
    need(c, "usage.read")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.effective_limits(%s)", (c["org_id"],))
        eff = cur.fetchone()
        cur.execute("SELECT warmup_stage, warmup_held, warmup_reason, paused_reason FROM ccm.org_limits")
        lmt = cur.fetchone()
        cur.execute("""SELECT count(*) AS n, count(*) FILTER (WHERE r.status = 'delivered') AS d,
                              count(*) FILTER (WHERE r.status = 'bounced') AS b, count(*) FILTER (WHERE r.status = 'complained') AS cpl
                         FROM ccm.message_recipients r JOIN ccm.send_jobs j USING (job_id) WHERE j.sent_at > now() - interval '7 days'""")
        q = cur.fetchone()
    n = q["n"] or 0
    return {"today": {"sent": eff["used_today"], "cap": eff["daily_cap"], "resets_at": eff["resets_at"]},
            "month": {"sent": eff["used_month"], "cap": eff["monthly_cap"]},
            "warmup": {"stage": lmt["warmup_stage"], "daily_cap": eff["daily_cap"], "held": lmt["warmup_held"] or bool(lmt["paused_reason"]),
                       "reason": lmt["paused_reason"] or lmt["warmup_reason"]},
            "quality_7d": {"delivered_rate": q["d"] / n if n else None, "bounce_rate": q["b"] / n if n else None,
                           "complaint_rate": q["cpl"] / n if n else None, "sample": n}}


@app.get("/api/org/audit")
def org_audit(req: Request, before: int | None = None, limit: int = 50):
    c = ctx(req)
    need(c, "org.audit")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.org_audit(%s,%s,%s)", (c["org_id"], before, lim(limit)))
        return {"items": cur.fetchall()}


# ---------------------------------------------------------------- Webhook Resend
@app.post("/hooks/resend")
def hook_resend(req: Request, raw: bytes = Depends(raw_body)):
    body = raw
    if len(body) > 1_000_000:
        raise Fail(413, "too_large")
    h = req.headers
    if not verify_webhook(os.environ.get("RESEND_WEBHOOK_SECRET", ""), h.get("svix-id", ""), h.get("svix-timestamp", ""), body,
                          h.get("svix-signature", "")):
        db.ops_event("webhook", "invalid_signature", None, "warn")
        LIMIT.check(f"hookbad:{ip_prefix(client_ip(req))}", 60, 300)   # Strang Härtung: nur Fehlversuche zählen
        raise Fail(401, "invalid_signature")
    try:
        ev = json.loads(body)
        typ, data = ev["type"], ev.get("data") or {}
    except (ValueError, KeyError, TypeError):
        raise Fail(400, "invalid") from None
    if typ == "email.received":
        to = data.get("to") or []
        to = [C.parse_addr(str(x))[1] for x in (to if isinstance(to, list) else [to])][:100]
        fname, femail = C.parse_addr(str(data.get("from") or ""))
        with db.system() as cur:
            cur.execute("SELECT ccm.inbound_receive(%s,%s,%s,%s,%s,%s) AS n",
                        (str(data.get("email_id") or "")[:100] or None, to, femail, fname, str(data.get("subject") or "")[:250],
                         data.get("created_at") or ev.get("created_at")))
            n = cur.fetchone()["n"]
        return {"ok": True, "stored": n}
    if not typ.startswith("email."):
        return {"ok": True}
    bounce = data.get("bounce") or {}
    hard = (bounce.get("type") or "").lower() not in ("transient", "undetermined") if typ == "email.bounced" else None
    detail = (bounce.get("subType") or bounce.get("message") or data.get("reason") or "")[:300] or None
    occurred = ev.get("created_at") or data.get("created_at")
    to = data.get("to") or []
    to = [C.parse_addr(str(x))[1] for x in (to if isinstance(to, list) else [to])][:100]
    with db.system() as cur:
        cur.execute("SELECT ccm.ingest_event(%s,%s,%s,%s,%s,%s,%s) AS fresh",
                    (h["svix-id"], typ, data.get("email_id"), occurred, to, hard, detail))
        cur.fetchone()
    return {"ok": True}


# ---------------------------------------------------------------- Ausbaumodule
# Jedes Modul ccm/r_<bereich>.py stellt `router = APIRouter()` bereit und importiert Hilfen aus ccm.app
# (ctx, need, body_json, audit, ...). Einbindung automatisch, Reihenfolge nach Name.
def _include_modules():
    import importlib
    import pkgutil
    from . import __path__ as _pkg_path
    for m in sorted(x.name for x in pkgutil.iter_modules(_pkg_path) if x.name.startswith("r_")):
        app.include_router(importlib.import_module(f"ccm.{m}").router)


_include_modules()
