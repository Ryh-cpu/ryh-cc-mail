"""Strang Domains/Postfächer (Business-Mail über Mailcow, siehe docs/MAILSERVER.md). Vertrag: api/fragments/domains.yaml.

Domains (Anspruch, DNS-Assistent, Prüfung, Eigentumsbestätigung), Postfächer (persönlich/gemeinsam), Mitglieder gemeinsamer
Postfächer, Weiterleitungen, Aliasse, Verteiler, App-Passwörter (nur einmal angezeigt), Speicherübersicht.
Der Sollzustand liegt in Postgres; core/ccm/w_domains.py gleicht ihn mit Mailcow ab. Ohne Mailcow-Konfiguration
bleibt alles 'pending_infrastructure' (nichts ist live). Mandant nur aus der Sitzung, Daten nur über RLS."""
from __future__ import annotations

import json
import re
import secrets
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request, Response

from . import db, dnscheck, mailcow
from .app import LIMIT, Fail, audit, body_json, ctx, dec_cursor, enc_cursor, lim, need, raw_body
from .mailcow import MailcowError

router = APIRouter()

CODES = {"domain_blocked": 422, "domain_taken": 409, "domain_exists": 409, "address_taken": 409, "invalid": 422,
         "conflict": 409, "limit_reached": 429}
_LOCAL = re.compile(r"^[a-z0-9]([a-z0-9._+-]{0,62}[a-z0-9])?$")
_EMAIL = re.compile(r"^[a-z0-9._%+'-]{1,64}@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f<>\"]")
RESERVED_LOCAL = {"mailer-daemon", "root", "_ryhcc"}
MIB = 1048576
GRACE_DAYS = 30


@contextmanager
def _tx(org: str):
    try:
        with db.tenant(org) as cur:
            yield cur
    except Fail as e:
        if e.code in CODES and e.status == 400:
            raise Fail(CODES[e.code], e.code, e.details) from None
        raise


def _pend() -> str:
    return "pending" if mailcow.configured() else "pending_infrastructure"


def _invalid(field: str, reason: str = "invalid"):
    raise Fail(422, "invalid", {"fields": {field: reason}})


def _uuid(v, field: str) -> str:
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, TypeError):
        _invalid(field)


def _bool(d: dict, key: str, default=None):
    v = d.get(key, default)
    if v is not None and not isinstance(v, bool):
        _invalid(key)
    return v


def _text(d: dict, key: str, maxlen: int, required: bool = False) -> str | None:
    v = d.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            _invalid(key, "required")
        return None
    if not isinstance(v, str) or len(v.strip()) > maxlen or _CTRL.search(v):
        _invalid(key)
    return v.strip()


def norm_domain(v) -> str:
    if not isinstance(v, str):
        _invalid("domain")
    d = v.strip().lower().rstrip(".")
    if d.startswith("http://") or d.startswith("https://") or "/" in d or "@" in d:
        _invalid("domain")
    try:
        d = d.encode("idna").decode("ascii") if any(ord(ch) > 127 for ch in d) else d
    except UnicodeError:
        _invalid("domain")
    if not (4 <= len(d) <= 253) or not _DOMAIN.match(d):
        _invalid("domain")
    return d


def _local(v, field: str = "local_part") -> str:
    if not isinstance(v, str):
        _invalid(field)
    lp = v.strip().lower()
    if not _LOCAL.match(lp) or ".." in lp:
        _invalid(field)
    if lp in RESERVED_LOCAL:
        _invalid(field, "reserved")
    return lp


def _emails(v, field: str, maxn: int) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > maxn:
        _invalid(field)
    out = []
    for a in v:
        if not isinstance(a, str) or len(a) > 254 or not _EMAIL.match(a.strip().lower()):
            _invalid(field)
        e = a.strip().lower()
        if e not in out:
            out.append(e)
    return out


def _quota(v) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < 50 * MIB or v > 1024 ** 4 or v % MIB:
        _invalid("quota_bytes")
    return v


# =====================================================================================================
# Gemeinsame Abfragen
# =====================================================================================================
D_COLS = ("d.domain_id, d.domain, d.purpose, d.status, d.verified_at, d.suspended_reason, d.dkim_selector, "
          "(d.dkim_txt IS NOT NULL) AS dkim_ready, d.dmarc_policy, d.dmarc_rua, d.mta_sts, d.tls_rpt, d.last_check_at, "
          "d.last_check_overall, d.sync_state, d.last_error, d.mailcow_synced_at, d.delete_after, d.created_at, d.updated_at, "
          "(SELECT count(*) FROM ccm.mailboxes m WHERE m.domain_id = d.domain_id AND m.status <> 'deleted') AS mailbox_count")


def _domain_out(r: dict) -> dict:
    r = dict(r)
    r["deleting"] = r.pop("delete_after") is not None
    r["infrastructure_pending"] = r["purpose"] == "business" and r["sync_state"] == "pending_infrastructure"
    return r


def _domain(cur, domain_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT * FROM ccm.mail_domains WHERE domain_id = %s AND deleted_at IS NULL{' FOR UPDATE' if lock else ''}",
                (domain_id,))
    d = cur.fetchone()
    if not d:
        raise Fail(404, "not_found")
    return d


def _domain_view(cur, domain_id) -> dict:
    cur.execute(f"SELECT {D_COLS} FROM ccm.mail_domains d WHERE d.domain_id = %s AND d.deleted_at IS NULL", (domain_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return _domain_out(r)


def _usable_domain(cur, domain_id) -> dict:
    """Domain für Postfächer/Aliasse/Verteiler: eigene, Zweck business, Eigentum bestätigt, nicht gesperrt/gelöscht."""
    d = _domain(cur, _uuid(domain_id, "domain_id"))
    if d["purpose"] != "business":
        raise Fail(422, "purpose_mismatch")
    if d["status"] not in ("verified", "active") or d["delete_after"] is not None:
        raise Fail(409, "domain_not_verified", {"status": d["status"]})
    return d


def _settings(cur, org: str) -> dict:
    cur.execute("SELECT external_forwarding, updated_at FROM ccm.mail_settings WHERE org_id = %s", (org,))
    return cur.fetchone() or {"external_forwarding": False, "updated_at": None}


def _external(cur, addrs: list[str]) -> list[str]:
    if not addrs:
        return []
    cur.execute("SELECT domain FROM ccm.mail_domains WHERE deleted_at IS NULL")
    own = {r["domain"] for r in cur.fetchall()}
    return [a for a in addrs if a.split("@", 1)[1] not in own]


def _gate_external(cur, org: str, addrs: list[str]):
    ext = _external(cur, addrs)
    if ext and not _settings(cur, org)["external_forwarding"]:
        raise Fail(403, "external_forwarding_disabled", {"count": len(ext)})


def _storage_check(cur, org: str, adding: int):
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ccm.mail_storage:{org}",))
    cur.execute("SELECT ccm.mail_storage(%s, %s) AS q", (org, adding))
    q = cur.fetchone()["q"]
    if not q["allowed"]:
        raise Fail(429, "limit_reached", {"kind": "storage_bytes", "limit": q["limit"], "adding": adding,
                                          "used": q["attachments_bytes"] + q["mailbox_allocated_bytes"]})


def _active_member(cur, org: str, user_id: str) -> bool:
    cur.execute("SELECT 1 FROM ccm.org_members(%s) WHERE user_id = %s AND status = 'active'", (org, user_id))
    return cur.fetchone() is not None


MB_COLS = ("mailbox_id, domain_id, local_part, address, kind, display_name, owner_user_id, quota_bytes, used_bytes, usage_at, "
           "status, forward_to, forward_keep_copy, sync_state, last_error, mailcow_synced_at, delete_after, created_at, updated_at")


def _mailbox(cur, mailbox_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {MB_COLS} FROM ccm.mailboxes WHERE mailbox_id = %s AND status <> 'deleted'{' FOR UPDATE' if lock else ''}",
                (mailbox_id,))
    m = cur.fetchone()
    if not m:
        raise Fail(404, "not_found")
    return m


def _rights(cur, c: dict, mb: dict) -> dict:
    admin = "mailboxes.manage" in c["permissions"]
    if mb["kind"] == "personal":
        own = str(mb["owner_user_id"]) == str(c["user_id"])
        return {"read": own, "send_as": own, "manage": admin, "forwarding": own or admin, "members": False, "app_passwords": own}
    cur.execute("SELECT can_read, can_send_as, can_manage FROM ccm.mailbox_members WHERE mailbox_id = %s AND user_id = %s",
                (mb["mailbox_id"], c["user_id"]))
    m = cur.fetchone() or {}
    mg = admin or bool(m.get("can_manage"))
    return {"read": bool(m.get("can_read")), "send_as": bool(m.get("can_send_as")), "manage": mg, "forwarding": mg,
            "members": mg, "app_passwords": bool(m.get("can_read"))}


def _mailbox_out(cur, c: dict, mb: dict) -> dict:
    o = dict(mb)
    o["external_forwarding_targets"] = _external(cur, list(o["forward_to"] or []))
    o["my_rights"] = _rights(cur, c, mb)
    o["infrastructure_pending"] = o["sync_state"] == "pending_infrastructure"
    return o


def _touch_deps(cur, mailbox_id, pend: str):
    cur.execute("""UPDATE ccm.mail_aliases SET sync_state = %s, next_attempt_at = now()
                    WHERE %s = ANY (target_mailbox_ids) AND status NOT IN ('deleted','deleting')""", (pend, mailbox_id))
    cur.execute("""UPDATE ccm.mail_lists l SET sync_state = %s, next_attempt_at = now()
                    WHERE l.status NOT IN ('deleted','deleting')
                      AND EXISTS (SELECT 1 FROM ccm.mail_list_members lm WHERE lm.list_id = l.list_id AND lm.mailbox_id = %s)""",
                (pend, mailbox_id))


def _touch_user(cur, user_id, pend: str):
    """sender_acl der persönlichen Postfächer eines Benutzers neu abgleichen (Senden-als für gemeinsame Postfächer)."""
    cur.execute("""UPDATE ccm.mailboxes SET sync_state = %s, next_attempt_at = now()
                    WHERE owner_user_id = %s AND status NOT IN ('deleted')""", (pend, user_id))


def _mailbox_ids(cur, ids, field: str) -> list[str]:
    if ids is None:
        return []
    if not isinstance(ids, list) or len(ids) > 50:
        _invalid(field)
    out = list(dict.fromkeys(_uuid(i, field) for i in ids))
    if out:
        cur.execute("SELECT count(*) AS n FROM ccm.mailboxes WHERE mailbox_id = ANY (%s::uuid[]) AND status NOT IN ('deleted','deleting')",
                    (out,))
        if cur.fetchone()["n"] != len(out):
            _invalid(field, "unknown_mailbox")
    return out


# =====================================================================================================
# Infrastruktur und Einstellungen
# =====================================================================================================
@router.get("/api/mail/infrastructure")
def infrastructure(req: Request):
    c = ctx(req)
    need(c, "mailboxes.read")
    cfg = dnscheck.config()
    ready = mailcow.configured() and cfg["mail_host"] is not None
    host = cfg["mail_host"]
    return {"state": "ready" if ready else "pending_infrastructure", "mailcow_configured": mailcow.configured(),
            "mail_host": host,
            "clients": {"imap": {"host": host, "port": 993, "security": "ssl"},
                        "smtp": [{"host": host, "port": 465, "security": "ssl"}, {"host": host, "port": 587, "security": "starttls"}]}
            if host else None}


@router.get("/api/mail/settings")
def settings_get(req: Request):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        return _settings(cur, c["org_id"])


@router.patch("/api/mail/settings")
def settings_patch(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "domains.manage")
    d = body_json(raw)
    ext = _bool(d, "external_forwarding")
    if ext is None:
        _invalid("external_forwarding", "required")
    with _tx(c["org_id"]) as cur:
        old = _settings(cur, c["org_id"])["external_forwarding"]
        cur.execute("""INSERT INTO ccm.mail_settings(org_id, external_forwarding, updated_by, updated_at) VALUES (%s,%s,%s, now())
                       ON CONFLICT (org_id) DO UPDATE SET external_forwarding = EXCLUDED.external_forwarding,
                         updated_by = EXCLUDED.updated_by, updated_at = now()""", (c["org_id"], ext, c["user_id"]))
        if old != ext:
            pend = _pend()
            # Weiterleitungen/Aliasse/Verteiler mit Zieladressen neu abgleichen (externe Ziele kommen hinzu bzw. fallen weg)
            cur.execute("""UPDATE ccm.mailboxes SET sync_state = %s, next_attempt_at = now()
                            WHERE cardinality(forward_to) > 0 AND status <> 'deleted'""", (pend,))
            cur.execute("""UPDATE ccm.mail_aliases SET sync_state = %s, next_attempt_at = now()
                            WHERE cardinality(target_addresses) > 0 AND status NOT IN ('deleted','deleting')""", (pend,))
            cur.execute("""UPDATE ccm.mail_lists l SET sync_state = %s, next_attempt_at = now()
                            WHERE l.status NOT IN ('deleted','deleting') AND EXISTS (
                              SELECT 1 FROM ccm.mail_list_members lm WHERE lm.list_id = l.list_id AND lm.email IS NOT NULL)""", (pend,))
            audit(cur, c, "mail.external_forwarding", "org", c["org_id"], {"enabled": ext}, req)
        return _settings(cur, c["org_id"])


# =====================================================================================================
# Domains
# =====================================================================================================
@router.get("/api/domains")
def domains_list(req: Request):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        cur.execute(f"SELECT {D_COLS} FROM ccm.mail_domains d WHERE d.deleted_at IS NULL ORDER BY d.domain")
        return {"items": [_domain_out(r) for r in cur.fetchall()], "next_cursor": None}


@router.post("/api/domains", status_code=201)
def domains_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "domains.manage")
    d = body_json(raw)
    dom = norm_domain(d.get("domain"))
    purpose = d.get("purpose", "business")
    if purpose not in ("business", "marketing"):
        _invalid("purpose")
    LIMIT.check(f"domain-claim:{c['org_id']}", 20, 3600)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.mail_domain_claim(%s,%s,%s,%s,%s) AS id",
                    (c["org_id"], c["user_id"], dom, purpose, secrets.token_hex(16)))
        did = cur.fetchone()["id"]
        audit(cur, c, "domain.claimed", "domain", str(did), {"purpose": purpose}, req)
        return _domain_view(cur, did)


@router.get("/api/domains/{domain_id}")
def domains_get(req: Request, domain_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        return _domain_view(cur, domain_id)


@router.patch("/api/domains/{domain_id}")
def domains_patch(req: Request, domain_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "domains.manage")
    d = body_json(raw)
    sets, vals = [], []
    if "dmarc_policy" in d:
        if d["dmarc_policy"] not in ("none", "quarantine", "reject"):
            _invalid("dmarc_policy")
        sets.append("dmarc_policy = %s"); vals.append(d["dmarc_policy"])
    if "dmarc_rua" in d:
        rua = d["dmarc_rua"]
        if rua is not None and (not isinstance(rua, str) or not _EMAIL.match(rua.strip().lower())):
            _invalid("dmarc_rua")
        sets.append("dmarc_rua = %s"); vals.append(rua.strip().lower() if rua else None)
    for k in ("mta_sts", "tls_rpt"):
        if k in d:
            sets.append(f"{k} = %s"); vals.append(_bool(d, k))
    if not sets:
        _invalid("body", "empty")
    with _tx(c["org_id"]) as cur:
        _domain(cur, domain_id, lock=True)
        cur.execute(f"UPDATE ccm.mail_domains SET {', '.join(sets)}, updated_at = now() WHERE domain_id = %s", (*vals, domain_id))
        audit(cur, c, "domain.updated", "domain", str(domain_id), {"fields": sorted(k for k in d if k in
                                                                        ("dmarc_policy", "dmarc_rua", "mta_sts", "tls_rpt"))}, req)
        return _domain_view(cur, domain_id)


@router.delete("/api/domains/{domain_id}", status_code=204)
def domains_delete(req: Request, domain_id: uuid.UUID):
    c = ctx(req)
    need(c, "domains.manage")
    with _tx(c["org_id"]) as cur:
        d = _domain(cur, domain_id, lock=True)
        cur.execute("""SELECT (SELECT count(*) FROM ccm.mailboxes WHERE domain_id = %(d)s AND status <> 'deleted')
                            + (SELECT count(*) FROM ccm.mail_aliases WHERE domain_id = %(d)s AND status <> 'deleted')
                            + (SELECT count(*) FROM ccm.mail_lists WHERE domain_id = %(d)s AND status <> 'deleted') AS n""",
                    {"d": domain_id})
        if cur.fetchone()["n"]:
            raise Fail(409, "domain_in_use")
        if d["mailcow_synced_at"] is None:
            cur.execute("DELETE FROM ccm.mail_domain_checks WHERE domain_id = %s", (domain_id,))
            cur.execute("DELETE FROM ccm.mail_domains WHERE domain_id = %s", (domain_id,))
        else:
            cur.execute("""UPDATE ccm.mail_domains SET delete_after = now(), sync_state = %s, next_attempt_at = now(), updated_at = now()
                            WHERE domain_id = %s""", (_pend(), domain_id))
        audit(cur, c, "domain.deleted", "domain", str(domain_id), {}, req)
    return Response(status_code=204)


@router.get("/api/domains/{domain_id}/dns")
def domains_dns(req: Request, domain_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    cfg = dnscheck.config()
    with _tx(c["org_id"]) as cur:
        d = _domain(cur, domain_id)
    return {"domain_id": d["domain_id"], "domain": d["domain"], "purpose": d["purpose"], "status": d["status"],
            "infrastructure_pending": d["purpose"] == "business" and (not mailcow.configured() or cfg["mail_host"] is None),
            "records": dnscheck.expected_records(d, cfg)}


def _record(cur, c: dict, d: dict, kind: str, res: dict) -> dict:
    cur.execute("SELECT ccm.mail_domain_record_check(%s,%s,%s,%s,%s,%s,%s) AS id",
                (c["org_id"], d["domain_id"], c["user_id"], kind, res["overall"], json.dumps(res["results"]), res["ready"]))
    cid = cur.fetchone()["id"]
    cur.execute("SELECT check_id, checked_at, kind, overall, results FROM ccm.mail_domain_checks WHERE check_id = %s", (cid,))
    return cur.fetchone()


@router.post("/api/domains/{domain_id}/check")
def domains_check(req: Request, domain_id: uuid.UUID):
    """Vollständige DNS-Prüfung. Stimmt der Eigentumsnachweis, wird die Domain dabei auch bestätigt."""
    c = ctx(req)
    need(c, "domains.manage")
    LIMIT.check(f"dnscheck:{c['org_id']}", 30, 300)
    with _tx(c["org_id"]) as cur:
        d = _domain(cur, domain_id)
    res = dnscheck.evaluate(d, dnscheck.config(), dnscheck.resolver())      # DNS außerhalb der Transaktion
    own = next(r for r in res["results"] if r["key"] == "ownership")
    with _tx(c["org_id"]) as cur:
        if own["status"] == "ok" and d["status"] == "pending_dns":
            cur.execute("SELECT ccm.mail_domain_mark_verified(%s,%s,%s)", (c["org_id"], domain_id, _pend()))
            audit(cur, c, "domain.verified", "domain", str(domain_id), {}, req)
        chk = _record(cur, c, d, "full", res)
        return {**chk, "ready": res["ready"], "domain": _domain_view(cur, domain_id)}


@router.post("/api/domains/{domain_id}/verify")
def domains_verify(req: Request, domain_id: uuid.UUID):
    """Nur Eigentumsnachweis (TXT _ryhcc-verify.<domain>). Voraussetzung für Postfächer, Aliasse und Verteiler."""
    c = ctx(req)
    need(c, "domains.manage")
    LIMIT.check(f"dnscheck:{c['org_id']}", 30, 300)
    with _tx(c["org_id"]) as cur:
        d = _domain(cur, domain_id)
    if d["status"] != "pending_dns":
        with _tx(c["org_id"]) as cur:
            return {"verified": True, "ownership": None, "domain": _domain_view(cur, domain_id)}
    own = dnscheck.ownership(d, dnscheck.resolver())
    ok = own["status"] == "ok"
    own["required"] = True
    with _tx(c["org_id"]) as cur:
        if ok:
            cur.execute("SELECT ccm.mail_domain_mark_verified(%s,%s,%s)", (c["org_id"], domain_id, _pend()))
            audit(cur, c, "domain.verified", "domain", str(domain_id), {}, req)
        _record(cur, c, d, "ownership", {"overall": "ok" if ok else "error", "results": [own], "ready": False})
        return {"verified": ok, "ownership": own, "domain": _domain_view(cur, domain_id)}


@router.get("/api/domains/{domain_id}/checks")
def domains_checks(req: Request, domain_id: uuid.UUID, limit: int = 10):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        _domain(cur, domain_id)
        cur.execute("""SELECT check_id, checked_at, kind, overall, results FROM ccm.mail_domain_checks WHERE domain_id = %s
                        ORDER BY checked_at DESC LIMIT %s""", (domain_id, max(1, min(int(limit), 50))))
        return {"items": cur.fetchall(), "next_cursor": None}


# =====================================================================================================
# Postfächer
# =====================================================================================================
@router.get("/api/mail/mailboxes")
def mailboxes_list(req: Request, domain_id: uuid.UUID | None = None, kind: str = "", limit: int = 50,
                   cursor: str | None = None):
    c = ctx(req)
    need(c, "mailboxes.read")
    if kind and kind not in ("personal", "shared"):
        _invalid("kind")
    n, cur_ = lim(limit), dec_cursor(cursor)
    where, vals = ["status <> 'deleted'"], []
    if domain_id:
        where.append("domain_id = %s"); vals.append(domain_id)
    if kind:
        where.append("kind = %s"); vals.append(kind)
    if cur_:
        where.append("(created_at, mailbox_id) < (%s, %s::uuid)"); vals += list(cur_)
    with _tx(c["org_id"]) as cur:
        cur.execute(f"SELECT {MB_COLS} FROM ccm.mailboxes WHERE {' AND '.join(where)} ORDER BY created_at DESC, mailbox_id DESC LIMIT %s",
                    (*vals, n + 1))
        rows = cur.fetchall()
        items = [_mailbox_out(cur, c, r) for r in rows[:n]]
    return {"items": items, "next_cursor": enc_cursor(rows[n - 1]["created_at"], rows[n - 1]["mailbox_id"]) if len(rows) > n else None}


@router.post("/api/mail/mailboxes", status_code=201)
def mailboxes_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    kind = d.get("kind")
    if kind not in ("personal", "shared"):
        _invalid("kind")
    lp = _local(d.get("local_part"))
    name = _text(d, "display_name", 120, required=True)
    quota = _quota(d.get("quota_bytes", 1024 * MIB))
    owner = _uuid(d.get("owner_user_id"), "owner_user_id") if kind == "personal" else None
    if kind == "shared" and d.get("owner_user_id") is not None:
        _invalid("owner_user_id")
    with _tx(c["org_id"]) as cur:
        dom = _usable_domain(cur, d.get("domain_id"))
        if owner and not _active_member(cur, c["org_id"], owner):
            _invalid("owner_user_id", "not_a_member")
        _storage_check(cur, c["org_id"], quota)
        cur.execute(f"""INSERT INTO ccm.mailboxes(org_id, domain_id, local_part, address, kind, display_name, owner_user_id,
                                                  quota_bytes, sync_state, created_by)
                        VALUES (%s,%s,%s,'',%s,%s,%s,%s,%s,%s) RETURNING {MB_COLS}""",
                    (c["org_id"], dom["domain_id"], lp, kind, name, owner, quota, _pend(), c["user_id"]))
        mb = cur.fetchone()
        audit(cur, c, "mailbox.created", "mailbox", str(mb["mailbox_id"]), {"kind": kind, "quota_bytes": quota}, req)
        return _mailbox_out(cur, c, mb)


@router.get("/api/mail/mailboxes/{mailbox_id}")
def mailboxes_get(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        return _mailbox_out(cur, c, _mailbox(cur, mailbox_id))


@router.patch("/api/mail/mailboxes/{mailbox_id}")
def mailboxes_patch(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id, lock=True)
        if mb["status"] == "deleting":
            raise Fail(409, "mailbox_deleting")
        sets, vals = [], []
        if "display_name" in d:
            sets.append("display_name = %s"); vals.append(_text(d, "display_name", 120, required=True))
        if "quota_bytes" in d:
            q = _quota(d["quota_bytes"])
            if q > mb["quota_bytes"]:
                _storage_check(cur, c["org_id"], q - mb["quota_bytes"])
            if mb["used_bytes"] and q < mb["used_bytes"]:
                _invalid("quota_bytes", "below_usage")
            sets.append("quota_bytes = %s"); vals.append(q)
        if "status" in d:
            if d["status"] not in ("active", "disabled"):
                _invalid("status")
            sets.append("status = %s"); vals.append(d["status"])
        if not sets:
            _invalid("body", "empty")
        pend = _pend()
        cur.execute(f"""UPDATE ccm.mailboxes SET {', '.join(sets)}, sync_state = %s, next_attempt_at = now(), updated_at = now()
                         WHERE mailbox_id = %s""", (*vals, pend, mailbox_id))
        if "status" in d and d["status"] != mb["status"]:
            _touch_deps(cur, mailbox_id, pend)
        audit(cur, c, "mailbox.updated", "mailbox", str(mailbox_id),
              {"fields": sorted(k for k in d if k in ("display_name", "quota_bytes", "status"))}, req)
        return _mailbox_out(cur, c, _mailbox(cur, mailbox_id))


@router.delete("/api/mail/mailboxes/{mailbox_id}", status_code=204)
def mailboxes_delete(req: Request, mailbox_id: uuid.UUID):
    """Nie abgeglichen → sofort weg. Sonst 30 Tage Schonfrist (in Mailcow deaktiviert, wiederherstellbar), danach endgültig."""
    c = ctx(req)
    need(c, "mailboxes.manage")
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id, lock=True)
        if mb["status"] == "deleting":
            return Response(status_code=204)
        pend = _pend()
        if mb["mailcow_synced_at"] is None:
            cur.execute("DELETE FROM ccm.mailboxes WHERE mailbox_id = %s", (mailbox_id,))
        else:
            cur.execute(f"""UPDATE ccm.mailboxes SET status = 'deleting', delete_after = now() + interval '{GRACE_DAYS} days',
                             sync_state = %s, next_attempt_at = now(), updated_at = now() WHERE mailbox_id = %s""", (pend, mailbox_id))
        cur.execute("""UPDATE ccm.mail_aliases SET target_mailbox_ids = array_remove(target_mailbox_ids, %s::uuid),
                              sync_state = %s, next_attempt_at = now()
                        WHERE %s::uuid = ANY (target_mailbox_ids) AND status NOT IN ('deleted','deleting')""", (mailbox_id, pend, mailbox_id))
        _touch_deps(cur, mailbox_id, pend)
        audit(cur, c, "mailbox.deleted", "mailbox", str(mailbox_id), {"grace_days": GRACE_DAYS if mb["mailcow_synced_at"] else 0}, req)
    return Response(status_code=204)


@router.post("/api/mail/mailboxes/{mailbox_id}/restore")
def mailboxes_restore(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.manage")
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id, lock=True)
        if mb["status"] != "deleting":
            raise Fail(409, "not_restorable")
        _storage_check(cur, c["org_id"], 0)
        pend = _pend()
        cur.execute("""UPDATE ccm.mailboxes SET status = 'active', delete_after = NULL, sync_state = %s, next_attempt_at = now(),
                              updated_at = now() WHERE mailbox_id = %s""", (pend, mailbox_id))
        _touch_deps(cur, mailbox_id, pend)
        audit(cur, c, "mailbox.restored", "mailbox", str(mailbox_id), {}, req)
        return _mailbox_out(cur, c, _mailbox(cur, mailbox_id))


@router.put("/api/mail/mailboxes/{mailbox_id}/forwarding")
def mailboxes_forwarding(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Weiterleitung setzen (leere Liste = aus). Externe Ziele nur mit Freigabe der Organisation (external_forwarding)."""
    c = ctx(req)
    need(c, "mailboxes.read")
    d = body_json(raw)
    addrs = _emails(d.get("addresses"), "addresses", 10)
    keep = _bool(d, "keep_copy", True)
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id, lock=True)
        if not _rights(cur, c, mb)["forwarding"]:
            raise Fail(403, "forbidden")
        if mb["address"] in addrs:
            _invalid("addresses", "self")
        _gate_external(cur, c["org_id"], addrs)
        cur.execute("""UPDATE ccm.mailboxes SET forward_to = %s, forward_keep_copy = %s, sync_state = %s, next_attempt_at = now(),
                              updated_at = now() WHERE mailbox_id = %s""", (addrs, keep, _pend(), mailbox_id))
        audit(cur, c, "mailbox.forwarding", "mailbox", str(mailbox_id),
              {"targets": len(addrs), "external": len(_external(cur, addrs)), "keep_copy": keep}, req)
        return _mailbox_out(cur, c, _mailbox(cur, mailbox_id))


# ------------------------------------------------------------------ Mitglieder gemeinsamer Postfächer
def _shared_for_members(cur, c: dict, mailbox_id, write: bool) -> dict:
    mb = _mailbox(cur, mailbox_id, lock=write)
    if mb["kind"] != "shared":
        raise Fail(422, "not_shared")
    if write and not _rights(cur, c, mb)["members"]:
        raise Fail(403, "forbidden")
    return mb


@router.get("/api/mail/mailboxes/{mailbox_id}/members")
def members_list(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        _shared_for_members(cur, c, mailbox_id, False)
        cur.execute("""SELECT mm.user_id, mm.can_read, mm.can_send_as, mm.can_manage, mm.added_at, om.display_name, om.email,
                              om.status AS member_status
                         FROM ccm.mailbox_members mm LEFT JOIN ccm.org_members(%s) om USING (user_id)
                        WHERE mm.mailbox_id = %s ORDER BY om.display_name NULLS LAST""", (c["org_id"], mailbox_id))
        return {"items": cur.fetchall(), "next_cursor": None}


@router.put("/api/mail/mailboxes/{mailbox_id}/members/{user_id}")
def members_put(req: Request, mailbox_id: uuid.UUID, user_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.read")
    d = body_json(raw)
    r, s, m = _bool(d, "can_read", True), _bool(d, "can_send_as", False), _bool(d, "can_manage", False)
    if not r and (s or m):
        _invalid("can_read", "required_for_other_rights")
    with _tx(c["org_id"]) as cur:
        _shared_for_members(cur, c, mailbox_id, True)
        if not _active_member(cur, c["org_id"], str(user_id)):
            raise Fail(404, "not_found")
        cur.execute("""INSERT INTO ccm.mailbox_members(org_id, mailbox_id, user_id, can_read, can_send_as, can_manage, added_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (mailbox_id, user_id) DO UPDATE SET can_read = EXCLUDED.can_read,
                         can_send_as = EXCLUDED.can_send_as, can_manage = EXCLUDED.can_manage
                       RETURNING user_id, can_read, can_send_as, can_manage, added_at""",
                    (c["org_id"], mailbox_id, user_id, r, s, m, c["user_id"]))
        row = cur.fetchone()
        _touch_user(cur, user_id, _pend())
        audit(cur, c, "mailbox.member_set", "mailbox", str(mailbox_id),
              {"user_id": str(user_id), "read": r, "send_as": s, "manage": m}, req)
        return row


@router.delete("/api/mail/mailboxes/{mailbox_id}/members/{user_id}", status_code=204)
def members_delete(req: Request, mailbox_id: uuid.UUID, user_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        _shared_for_members(cur, c, mailbox_id, True)
        cur.execute("DELETE FROM ccm.mailbox_members WHERE mailbox_id = %s AND user_id = %s RETURNING user_id", (mailbox_id, user_id))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        # App-Passwörter des Mitglieds für dieses Postfach widerrufen (Worker löscht sie in Mailcow)
        cur.execute("""UPDATE ccm.mail_app_passwords SET revoked_at = now(), next_attempt_at = now()
                        WHERE mailbox_id = %s AND user_id = %s AND revoked_at IS NULL""", (mailbox_id, user_id))
        _touch_user(cur, user_id, _pend())
        audit(cur, c, "mailbox.member_removed", "mailbox", str(mailbox_id), {"user_id": str(user_id)}, req)
    return Response(status_code=204)


# ------------------------------------------------------------------ App-Passwörter
AP_COLS = "app_password_id, mailbox_id, user_id, name, protocols, created_at, revoked_at, (mailcow_id IS NOT NULL) AS provisioned"


@router.get("/api/mail/mailboxes/{mailbox_id}/app-passwords")
def app_passwords_list(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id)
        admin = "mailboxes.manage" in c["permissions"]
        if not admin and not _rights(cur, c, mb)["app_passwords"]:
            raise Fail(403, "forbidden")
        cur.execute(f"""SELECT {AP_COLS} FROM ccm.mail_app_passwords WHERE mailbox_id = %s AND revoked_at IS NULL
                          AND (%s OR user_id = %s) ORDER BY created_at DESC""", (mailbox_id, admin, c["user_id"]))
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/mail/mailboxes/{mailbox_id}/app-passwords", status_code=201)
def app_passwords_create(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Erzeugt ein App-Passwort für IMAP/SMTP-Clients. Das Passwort steht nur in dieser Antwort und wird nie gespeichert."""
    c = ctx(req)
    need(c, "mailboxes.read")
    d = body_json(raw)
    name = _text(d, "name", 60, required=True)
    protos = d.get("protocols", ["imap", "smtp"])
    if not isinstance(protos, list) or not protos or any(p not in mailcow.APP_PROTOCOLS for p in protos):
        _invalid("protocols")
    protos = sorted(set(protos))
    LIMIT.check(f"app-pw:{c['user_id']}", 10, 3600)
    if not mailcow.configured():
        raise Fail(503, "pending_infrastructure")
    pw = secrets.token_urlsafe(24)
    with _tx(c["org_id"]) as cur:
        mb = _mailbox(cur, mailbox_id, lock=True)
        rights = _rights(cur, c, mb)
        if not rights["app_passwords"]:
            raise Fail(403, "forbidden")
        if "smtp" in protos and not rights["send_as"]:
            _invalid("protocols", "send_not_allowed")
        if mb["status"] != "active" or mb["mailcow_synced_at"] is None:
            raise Fail(409, "mailbox_not_ready", {"sync_state": mb["sync_state"]})
        cur.execute("""SELECT count(*) AS n FROM ccm.mail_app_passwords WHERE mailbox_id = %s AND user_id = %s AND revoked_at IS NULL""",
                    (mailbox_id, c["user_id"]))
        if cur.fetchone()["n"] >= 10:
            raise Fail(429, "limit_reached", {"kind": "app_passwords", "limit": 10})
        cur.execute(f"""INSERT INTO ccm.mail_app_passwords(org_id, mailbox_id, user_id, name, protocols)
                        VALUES (%s,%s,%s,%s,%s) RETURNING {AP_COLS}""", (c["org_id"], mailbox_id, c["user_id"], name, protos))
        ap = cur.fetchone()
        try:
            with mailcow.Mailcow.from_env() as mc:
                mid = mc.add_app_password(mb["address"], f"ryhcc-{ap['app_password_id']}", pw, protos)
        except MailcowError as e:
            raise Fail(502, "mailcow_error", {"code": e.code}) from None
        cur.execute("UPDATE ccm.mail_app_passwords SET mailcow_id = %s WHERE app_password_id = %s", (mid, ap["app_password_id"]))
        audit(cur, c, "mailbox.app_password_created", "mailbox", str(mailbox_id),
              {"app_password_id": str(ap["app_password_id"]), "protocols": protos}, req)
    host = dnscheck.config()["mail_host"]
    return {**ap, "provisioned": True, "password": pw, "username": mb["address"],
            "clients": {"imap": {"host": host, "port": 993, "security": "ssl"},
                        "smtp": {"host": host, "port": 465, "security": "ssl"}} if host else None}


@router.delete("/api/mail/mailboxes/{mailbox_id}/app-passwords/{app_password_id}", status_code=204)
def app_passwords_delete(req: Request, mailbox_id: uuid.UUID, app_password_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    admin = "mailboxes.manage" in c["permissions"]
    with _tx(c["org_id"]) as cur:
        cur.execute("""SELECT app_password_id, user_id, mailcow_id FROM ccm.mail_app_passwords
                        WHERE app_password_id = %s AND mailbox_id = %s AND revoked_at IS NULL FOR UPDATE""", (app_password_id, mailbox_id))
        ap = cur.fetchone()
        if not ap or (not admin and str(ap["user_id"]) != str(c["user_id"])):
            raise Fail(404, "not_found")
        done = None
        if ap["mailcow_id"] is not None and mailcow.configured():
            try:
                with mailcow.Mailcow.from_env() as mc:
                    mc.delete_app_password(ap["mailcow_id"])
                done = "now()"
            except MailcowError:
                done = None            # Worker versucht es erneut
        cur.execute(f"""UPDATE ccm.mail_app_passwords SET revoked_at = now(), next_attempt_at = now(),
                               remote_deleted_at = {done or 'NULL'} WHERE app_password_id = %s""", (app_password_id,))
        audit(cur, c, "mailbox.app_password_revoked", "mailbox", str(mailbox_id), {"app_password_id": str(app_password_id)}, req)
    return Response(status_code=204)


# =====================================================================================================
# Aliasse
# =====================================================================================================
AL_COLS = ("alias_id, domain_id, local_part, address, target_mailbox_ids, target_addresses, description, status, sync_state, "
           "last_error, mailcow_synced_at, created_at, updated_at")


def _alias(cur, alias_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {AL_COLS} FROM ccm.mail_aliases WHERE alias_id = %s AND status NOT IN ('deleted','deleting')"
                f"{' FOR UPDATE' if lock else ''}", (alias_id,))
    a = cur.fetchone()
    if not a:
        raise Fail(404, "not_found")
    return a


def _alias_out(cur, a: dict) -> dict:
    return {**a, "external_targets": _external(cur, list(a["target_addresses"] or []))}


@router.get("/api/mail/aliases")
def aliases_list(req: Request, domain_id: uuid.UUID | None = None):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""SELECT {AL_COLS} FROM ccm.mail_aliases WHERE status NOT IN ('deleted','deleting')
                          AND (%s::uuid IS NULL OR domain_id = %s::uuid) ORDER BY address LIMIT 1000""", (domain_id, domain_id))
        return {"items": [_alias_out(cur, a) for a in cur.fetchall()], "next_cursor": None}


def _alias_targets(cur, c: dict, d: dict, cur_ids=None, cur_addrs=None) -> tuple[list, list]:
    ids = _mailbox_ids(cur, d["target_mailbox_ids"], "target_mailbox_ids") if "target_mailbox_ids" in d else list(cur_ids or [])
    addrs = _emails(d.get("target_addresses"), "target_addresses", 20) if "target_addresses" in d else list(cur_addrs or [])
    if not ids and not addrs:
        _invalid("target_mailbox_ids", "required")
    _gate_external(cur, c["org_id"], addrs)
    return ids, addrs


@router.post("/api/mail/aliases", status_code=201)
def aliases_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    lp = _local(d.get("local_part"))
    desc = _text(d, "description", 200)
    with _tx(c["org_id"]) as cur:
        dom = _usable_domain(cur, d.get("domain_id"))
        ids, addrs = _alias_targets(cur, c, d)
        if f"{lp}@{dom['domain']}" in addrs:
            _invalid("target_addresses", "self")
        cur.execute(f"""INSERT INTO ccm.mail_aliases(org_id, domain_id, local_part, address, target_mailbox_ids, target_addresses,
                                                     description, sync_state, created_by)
                        VALUES (%s,%s,%s,'',%s::uuid[],%s,%s,%s,%s) RETURNING {AL_COLS}""",
                    (c["org_id"], dom["domain_id"], lp, ids, addrs, desc, _pend(), c["user_id"]))
        a = cur.fetchone()
        audit(cur, c, "alias.created", "alias", str(a["alias_id"]), {"targets": len(ids) + len(addrs)}, req)
        return _alias_out(cur, a)


@router.get("/api/mail/aliases/{alias_id}")
def aliases_get(req: Request, alias_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        return _alias_out(cur, _alias(cur, alias_id))


@router.patch("/api/mail/aliases/{alias_id}")
def aliases_patch(req: Request, alias_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    with _tx(c["org_id"]) as cur:
        a = _alias(cur, alias_id, lock=True)
        ids, addrs = _alias_targets(cur, c, d, a["target_mailbox_ids"], a["target_addresses"])
        if a["address"] in addrs:
            _invalid("target_addresses", "self")
        desc = _text(d, "description", 200) if "description" in d else a["description"]
        status = d.get("status", a["status"])
        if status not in ("active", "disabled"):
            _invalid("status")
        cur.execute(f"""UPDATE ccm.mail_aliases SET target_mailbox_ids = %s::uuid[], target_addresses = %s, description = %s,
                               status = %s, sync_state = %s, next_attempt_at = now(), updated_at = now()
                         WHERE alias_id = %s RETURNING {AL_COLS}""", (ids, addrs, desc, status, _pend(), alias_id))
        a = cur.fetchone()
        audit(cur, c, "alias.updated", "alias", str(alias_id), {"targets": len(ids) + len(addrs)}, req)
        return _alias_out(cur, a)


@router.delete("/api/mail/aliases/{alias_id}", status_code=204)
def aliases_delete(req: Request, alias_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.manage")
    with _tx(c["org_id"]) as cur:
        a = _alias(cur, alias_id, lock=True)
        if a["mailcow_synced_at"] is None:
            cur.execute("DELETE FROM ccm.mail_aliases WHERE alias_id = %s", (alias_id,))
        else:
            cur.execute("""UPDATE ccm.mail_aliases SET status = 'deleting', sync_state = %s, next_attempt_at = now(), updated_at = now()
                            WHERE alias_id = %s""", (_pend(), alias_id))
        audit(cur, c, "alias.deleted", "alias", str(alias_id), {}, req)
    return Response(status_code=204)


# =====================================================================================================
# Verteiler
# =====================================================================================================
LI_COLS = ("list_id, domain_id, local_part, address, display_name, moderation, allowed_senders, status, sync_state, last_error, "
           "mailcow_synced_at, created_at, updated_at")


def _list(cur, list_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {LI_COLS} FROM ccm.mail_lists WHERE list_id = %s AND status NOT IN ('deleted','deleting')"
                f"{' FOR UPDATE' if lock else ''}", (list_id,))
    li = cur.fetchone()
    if not li:
        raise Fail(404, "not_found")
    return li


def _list_out(cur, li: dict) -> dict:
    cur.execute("""SELECT lm.member_id, lm.mailbox_id, coalesce(m.address, lm.email) AS address, lm.email IS NOT NULL AS by_address
                     FROM ccm.mail_list_members lm LEFT JOIN ccm.mailboxes m USING (mailbox_id)
                    WHERE lm.list_id = %s ORDER BY 3""", (li["list_id"],))
    members = cur.fetchall()
    ext = set(_external(cur, [m["address"] for m in members if m["by_address"]]))
    for m in members:
        m["external"] = m.pop("by_address") and m["address"] in ext
    return {**li, "members": members, "requires_list_processor": li["moderation"] != "none" or bool(li["allowed_senders"])}


def _list_fields(d: dict, partial: bool) -> dict:
    out = {}
    if not partial or "display_name" in d:
        out["display_name"] = _text(d, "display_name", 120, required=True)
    if not partial or "moderation" in d:
        mod = d.get("moderation", "none")
        if mod not in ("none", "members_only", "moderated"):
            _invalid("moderation")
        out["moderation"] = mod
    if not partial or "allowed_senders" in d:
        out["allowed_senders"] = _emails(d.get("allowed_senders"), "allowed_senders", 50)
    return out


def _set_list_members(cur, c: dict, list_id, members):
    if not isinstance(members, list) or len(members) > 500:
        _invalid("members")
    ids, emails = [], []
    for m in members:
        if not isinstance(m, dict) or (("mailbox_id" in m) == ("email" in m)):
            _invalid("members")
        if "mailbox_id" in m:
            ids.append(m["mailbox_id"])
        else:
            emails += _emails([m["email"]], "members", 1)
    ids = _mailbox_ids(cur, ids, "members") if len(ids) <= 50 else None
    if ids is None:
        _invalid("members", "too_many_mailboxes")
    _gate_external(cur, c["org_id"], emails)
    cur.execute("DELETE FROM ccm.mail_list_members WHERE list_id = %s", (list_id,))
    for i in ids:
        cur.execute("INSERT INTO ccm.mail_list_members(org_id, list_id, mailbox_id) VALUES (%s,%s,%s)", (c["org_id"], list_id, i))
    for e in dict.fromkeys(emails):
        cur.execute("INSERT INTO ccm.mail_list_members(org_id, list_id, email) VALUES (%s,%s,%s)", (c["org_id"], list_id, e))
    return len(ids) + len(set(emails))


@router.get("/api/mail/lists")
def lists_list(req: Request, domain_id: uuid.UUID | None = None):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""SELECT {LI_COLS} FROM ccm.mail_lists WHERE status NOT IN ('deleted','deleting')
                          AND (%s::uuid IS NULL OR domain_id = %s::uuid) ORDER BY address LIMIT 500""", (domain_id, domain_id))
        return {"items": [_list_out(cur, li) for li in cur.fetchall()], "next_cursor": None}


@router.post("/api/mail/lists", status_code=201)
def lists_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    lp = _local(d.get("local_part"))
    f = _list_fields(d, False)
    with _tx(c["org_id"]) as cur:
        dom = _usable_domain(cur, d.get("domain_id"))
        cur.execute(f"""INSERT INTO ccm.mail_lists(org_id, domain_id, local_part, address, display_name, moderation, allowed_senders,
                                                   sync_state, created_by)
                        VALUES (%s,%s,%s,'',%s,%s,%s,%s,%s) RETURNING {LI_COLS}""",
                    (c["org_id"], dom["domain_id"], lp, f["display_name"], f["moderation"], f["allowed_senders"], _pend(),
                     c["user_id"]))
        li = cur.fetchone()
        n = _set_list_members(cur, c, li["list_id"], d.get("members") or [])
        audit(cur, c, "list.created", "list", str(li["list_id"]), {"members": n, "moderation": f["moderation"]}, req)
        return _list_out(cur, li)


@router.get("/api/mail/lists/{list_id}")
def lists_get(req: Request, list_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        return _list_out(cur, _list(cur, list_id))


@router.patch("/api/mail/lists/{list_id}")
def lists_patch(req: Request, list_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "mailboxes.manage")
    d = body_json(raw)
    f = _list_fields(d, True)
    if "status" in d:
        if d["status"] not in ("active", "disabled"):
            _invalid("status")
        f["status"] = d["status"]
    with _tx(c["org_id"]) as cur:
        _list(cur, list_id, lock=True)
        if f:
            cols = ", ".join(f"{k} = %s" for k in f)
            cur.execute(f"UPDATE ccm.mail_lists SET {cols} WHERE list_id = %s", (*f.values(), list_id))
        if "members" in d:
            _set_list_members(cur, c, list_id, d["members"])
        cur.execute("UPDATE ccm.mail_lists SET sync_state = %s, next_attempt_at = now(), updated_at = now() WHERE list_id = %s",
                    (_pend(), list_id))
        audit(cur, c, "list.updated", "list", str(list_id), {"fields": sorted(set(f) | ({"members"} & set(d)))}, req)
        return _list_out(cur, _list(cur, list_id))


@router.delete("/api/mail/lists/{list_id}", status_code=204)
def lists_delete(req: Request, list_id: uuid.UUID):
    c = ctx(req)
    need(c, "mailboxes.manage")
    with _tx(c["org_id"]) as cur:
        li = _list(cur, list_id, lock=True)
        if li["mailcow_synced_at"] is None:
            cur.execute("DELETE FROM ccm.mail_lists WHERE list_id = %s", (list_id,))
        else:
            cur.execute("""UPDATE ccm.mail_lists SET status = 'deleting', sync_state = %s, next_attempt_at = now(), updated_at = now()
                            WHERE list_id = %s""", (_pend(), list_id))
        audit(cur, c, "list.deleted", "list", str(list_id), {}, req)
    return Response(status_code=204)


# =====================================================================================================
# Speicher
# =====================================================================================================
@router.get("/api/mail/storage")
def storage(req: Request):
    c = ctx(req)
    need(c, "mailboxes.read")
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT ccm.mail_storage(%s, 0) AS q", (c["org_id"],))
        q = cur.fetchone()["q"]
        cur.execute("""SELECT mailbox_id, address, kind, quota_bytes, used_bytes, usage_at, status FROM ccm.mailboxes
                        WHERE status <> 'deleted' ORDER BY quota_bytes DESC, address LIMIT 1000""")
        q.pop("adding", None)
        q.pop("allowed", None)
        return {**q, "mailboxes": cur.fetchall(), "usage_source": "mailcow" if mailcow.configured() else "none"}


