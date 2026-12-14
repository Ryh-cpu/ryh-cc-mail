"""API-Modul Kontakte und Einwilligung (Vertrag: api/fragments/contacts.yaml).
- Kontaktgruppen (CRUD, Mitglieder in Mengen bis 1000), CSV-Export (BOM, Formeln entschärft, nur Anzahl im Protokoll)
- Einwilligung je Kontakt: Verlauf, Nachweis erfassen, Widerruf, Double-Opt-in (Bestätigungsmail über ccm.system_mails)
- Sperrliste (Liste, manuell sperren, entsperren nur 'manual'/'unsubscribed', CSV-Import)
- Betroffenenrechte: Datenauskunft (JSON) und „Vergessen“ (ccm.forget_contact); Kontaktaktivität
- Öffentliche Seiten ohne Anmeldung: /u/{org}/{scope}/{ref}/{token} (Abmeldung, RFC 8058 One-Click) und /c/{org}/{token} (DOI)
  Diese Seiten sind serverseitig gerendert (en/de/vi, ohne JavaScript, strenge CSP mit Nonce nur für das eigene Stylesheet).
Einwilligungsstatus = jüngste Zeile je (Kontakt, Zweck). Rechtliche Prüfung (DSGVO, VN Dekret 13/2023, Dekret 91/2020) steht aus."""
from __future__ import annotations

import base64
import csv
import hashlib
import html
import io
import json
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

from fastapi import Depends, APIRouter, File, Request, Response, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import content as C
from . import csvimport, db, unsub
from .app import (raw_body, CONTACT_COLS, LIMIT, RELATIONSHIPS, Fail, _contact_out, app, audit, body_json, client_ip, ctx, dec_cursor,
                  enc_cursor, lim, need)
from .security import ip_prefix
from .w_contacts import doi_token, doi_token_hash

router = APIRouter()

LOCALES = ("en", "de", "vi")
CONSENT_STATES = ("none", "pending", "granted", "withdrawn")
ORG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,100}$")
CCOLS = ", ".join("c." + x.strip() for x in CONTACT_COLS.split(","))
MAX_BULK = 1000


# ---------------------------------------------------------------- Hilfen
def _h(org_id: str, email_norm: str) -> bytes:
    """Wie ccm.email_hash: sha256(org || ':' || email_norm)."""
    return hashlib.sha256(f"{org_id}:{email_norm}".encode()).digest()


def _unsubscribed(cur, org_id: str, k: dict) -> bool:
    """Hat sich die Person abgemeldet (Abmeldesperre oder Widerruf per Abmeldelink nach dem letzten Double-Opt-in)?
    Dann ist nur ein neuer Double-Opt-in zulässig, keine manuell erfasste Einwilligung."""
    cur.execute("""SELECT EXISTS (SELECT 1 FROM ccm.suppressions WHERE email_hash = %s AND reason = 'unsubscribed')
                       OR EXISTS (SELECT 1 FROM ccm.consents w WHERE w.contact_id = %s AND w.purpose = 'marketing'
                                     AND w.status = 'withdrawn' AND w.method = 'unsubscribe'
                                     AND w.at > coalesce((SELECT max(d.at) FROM ccm.consents d WHERE d.contact_id = w.contact_id
                                                            AND d.purpose = 'marketing' AND d.status = 'granted'
                                                            AND d.method = 'double_opt_in'), '-infinity')) AS u""",
                (_h(org_id, k["email_norm"]), k["contact_id"]))
    return cur.fetchone()["u"]


def _str(d: dict, f: str, mn: int, mx: int, required: bool, errs: dict) -> str | None:
    v = d.get(f)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs[f] = "required"
        return None
    if not isinstance(v, str) or not (mn <= len(v.strip()) <= mx) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", v):
        errs[f] = "invalid"
        return None
    return v.strip()


def _uuids(v, field: str) -> list[str]:
    if not isinstance(v, list) or not v or len(v) > MAX_BULK:
        raise Fail(422, "invalid", {"fields": {field: f"1_to_{MAX_BULK}_ids"}})
    out = []
    try:
        for x in v:
            out.append(str(uuid.UUID(str(x))))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None
    return list(dict.fromkeys(out))


def _loc(v) -> str | None:
    v = (v or "").strip().lower()[:2] if isinstance(v, str) else ""
    return v if v in LOCALES else None


def _contact(cur, contact_id) -> dict:
    cur.execute(f"SELECT {CONTACT_COLS} FROM ccm.contacts WHERE contact_id = %s", (contact_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _ip(req: Request) -> str | None:
    return ip_prefix(client_ip(req))


# ================================================================= Kontaktgruppen
# marketing_allowed_count ist teuer (Einwilligung + Sperrliste je Mitglied): nur in GET /api/contact-groups/{id}, sonst null
GROUP_SELECT = """SELECT g.group_id, g.name, g.description, g.created_at, g.updated_at,
       (SELECT count(*) FROM ccm.contact_group_members m WHERE m.group_id = g.group_id) AS member_count,
       {mac} AS marketing_allowed_count
  FROM ccm.contact_groups g"""
GROUP_MAC = "(SELECT count(*) FROM ccm.marketing_audience(%s, ARRAY[g.group_id], NULL::text[]))"
GROUP_SELECT_LIST = GROUP_SELECT.format(mac="NULL::bigint")


def _group_input(d: dict, partial: bool) -> dict:
    errs, out = {}, {}
    if "name" in d or not partial:
        out["name"] = _str(d, "name", 1, 80, True, errs)
    if "description" in d:
        out["description"] = _str(d, "description", 0, 300, False, errs)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _group(cur, org_id: str, group_id, counts: bool = False) -> dict:
    if counts:
        cur.execute(GROUP_SELECT.format(mac=GROUP_MAC) + " WHERE g.group_id = %s", (org_id, group_id))
    else:
        cur.execute(GROUP_SELECT_LIST + " WHERE g.group_id = %s", (group_id,))
    g = cur.fetchone()
    if not g:
        raise Fail(404, "not_found")
    return g


@router.get("/api/contact-groups")
def groups_list(req: Request, q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    cur_ = dec_cursor(cursor)
    where, args = ["TRUE"], []
    if q:
        where.append("lower(g.name) LIKE %s")
        args.append("%" + q.lower().replace("%", "").replace("_", "")[:80] + "%")
    if cur_:
        where.append("(g.created_at, g.group_id) < (%s, %s::uuid)")
        args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"{GROUP_SELECT_LIST} WHERE {' AND '.join(where)} ORDER BY g.created_at DESC, g.group_id DESC LIMIT %s", args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": rows, "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["group_id"]) if more else None}


@router.post("/api/contact-groups", status_code=201)
def groups_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    d = _group_input(body_json(raw), partial=False)
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT group_id FROM ccm.contact_groups WHERE name = %s", (d["name"],))
        ex = cur.fetchone()
        if ex:
            raise Fail(409, "group_exists", {"group_id": str(ex["group_id"])})
        cur.execute("INSERT INTO ccm.contact_groups(org_id, name, description, created_by) VALUES (%s,%s,%s,%s) RETURNING group_id",
                    (c["org_id"], d["name"], d.get("description"), c["user_id"]))
        gid = cur.fetchone()["group_id"]
        audit(cur, c, "group.created", "contact_group", str(gid), None, req)
        return _group(cur, c["org_id"], gid)


@router.get("/api/contact-groups/{group_id}")
def groups_get(req: Request, group_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.read")
    with db.tenant(c["org_id"]) as cur:
        return _group(cur, c["org_id"], group_id, counts=True)


@router.patch("/api/contact-groups/{group_id}")
def groups_patch(req: Request, group_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    d = _group_input(body_json(raw), partial=True)
    with db.tenant(c["org_id"]) as cur:
        _group(cur, c["org_id"], group_id)
        if d:
            if "name" in d:
                cur.execute("SELECT group_id FROM ccm.contact_groups WHERE name = %s AND group_id <> %s", (d["name"], group_id))
                if cur.fetchone():
                    raise Fail(409, "group_exists")
            sets = ", ".join(f"{k} = %s" for k in d) + ", updated_at = now()"
            cur.execute(f"UPDATE ccm.contact_groups SET {sets} WHERE group_id = %s", list(d.values()) + [group_id])
            audit(cur, c, "group.updated", "contact_group", str(group_id), {"fields": sorted(d)}, req)
        return _group(cur, c["org_id"], group_id)


@router.delete("/api/contact-groups/{group_id}", status_code=204)
def groups_delete(req: Request, group_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.write")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.contact_groups WHERE group_id = %s RETURNING group_id", (group_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "group.deleted", "contact_group", str(group_id), None, req)
    return Response(status_code=204)


@router.get("/api/contact-groups/{group_id}/members")
def groups_members(req: Request, group_id: uuid.UUID, q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    cur_ = dec_cursor(cursor)
    where, args = ["m.group_id = %s"], [group_id]
    if q:
        p = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        where.append("(c.email_norm LIKE %s OR lower(coalesce(c.first_name,'') || ' ' || coalesce(c.last_name,'')) LIKE %s)")
        args += [p, p]
    if cur_:
        where.append("(m.added_at, c.contact_id) < (%s, %s::uuid)")
        args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        g = _group(cur, c["org_id"], group_id)
        cur.execute(f"""SELECT {CCOLS}, m.added_at FROM ccm.contact_group_members m JOIN ccm.contacts c USING (contact_id)
                         WHERE {' AND '.join(where)} ORDER BY m.added_at DESC, c.contact_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        added = {r["contact_id"]: r["added_at"] for r in rows}
        items = _contact_out(cur, [{k: v for k, v in r.items() if k != "added_at"} for r in rows], c["org_id"])
    for i in items:
        i["added_at"] = added[i["contact_id"]]
    return {"items": items, "total": g["member_count"],
            "next_cursor": enc_cursor(rows[-1]["added_at"], rows[-1]["contact_id"]) if more else None}


@router.post("/api/contact-groups/{group_id}/members")
def groups_add(req: Request, group_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    ids = _uuids(body_json(raw).get("contact_ids"), "contact_ids")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT group_id FROM ccm.contact_groups WHERE group_id = %s FOR UPDATE", (group_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        # nur Kontakte des eigenen Mandanten (RLS): fremde IDs zählen als not_found
        cur.execute("""WITH ok AS (SELECT contact_id FROM ccm.contacts WHERE contact_id = ANY(%s::uuid[])),
                            ins AS (INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id)
                                    SELECT %s, %s, contact_id FROM ok ON CONFLICT DO NOTHING RETURNING 1)
                       SELECT (SELECT count(*) FROM ok) AS found, (SELECT count(*) FROM ins) AS added""", (ids, c["org_id"], group_id))
        r = cur.fetchone()
        cur.execute("UPDATE ccm.contact_groups SET updated_at = now() WHERE group_id = %s", (group_id,))
        audit(cur, c, "group.members_added", "contact_group", str(group_id), {"added": r["added"]}, req)
    return {"added": r["added"], "already_member": r["found"] - r["added"], "not_found": len(ids) - r["found"]}


@router.post("/api/contact-groups/{group_id}/members/remove")
def groups_remove(req: Request, group_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    ids = _uuids(body_json(raw).get("contact_ids"), "contact_ids")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT group_id FROM ccm.contact_groups WHERE group_id = %s FOR UPDATE", (group_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        cur.execute("DELETE FROM ccm.contact_group_members WHERE group_id = %s AND contact_id = ANY(%s::uuid[])", (group_id, ids))
        n = cur.rowcount
        cur.execute("UPDATE ccm.contact_groups SET updated_at = now() WHERE group_id = %s", (group_id,))
        audit(cur, c, "group.members_removed", "contact_group", str(group_id), {"removed": n}, req)
    return {"removed": n}


# ================================================================= CSV-Export
EXPORT_HEADER = ["email", "first_name", "last_name", "salutation", "organisation", "locale", "tags", "relationship", "source",
                 "marketing_consent", "marketing_consent_at", "suppressed", "created_at"]


def csv_safe(v) -> str:
    """Gegen CSV-/Formel-Injection: Werte mit =, +, -, @ (oder Tab/CR) am Anfang bekommen ein führendes '."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _export_where(org_id: str, group_id, tag: str, relationship: str, consent: str) -> tuple[list[str], list]:
    where, args = ["TRUE"], []
    if group_id:
        try:
            gid = str(uuid.UUID(group_id))
        except ValueError:
            raise Fail(422, "invalid", {"fields": {"group_id": "invalid"}}) from None
        where.append("EXISTS (SELECT 1 FROM ccm.contact_group_members gm WHERE gm.contact_id = c.contact_id AND gm.group_id = %s)")
        args.append(gid)
    if tag:
        where.append("%s = ANY(c.tags)")
        args.append(tag[:40])
    if relationship:
        if relationship not in RELATIONSHIPS:
            raise Fail(422, "invalid", {"fields": {"relationship": "invalid"}})
        where.append("c.relationship = %s")
        args.append(relationship)
    if consent:
        if consent not in CONSENT_STATES:
            raise Fail(422, "invalid", {"fields": {"consent": "invalid"}})
        if consent == "none":
            where.append("k.status IS NULL")
        else:
            where.append("k.status = %s")
            args.append(consent)
    return where, args


EXPORT_FROM = """FROM ccm.contacts c
  LEFT JOIN LATERAL (SELECT status, at FROM ccm.consents x WHERE x.contact_id = c.contact_id AND x.purpose = 'marketing'
                      ORDER BY x.at DESC, x.consent_id DESC LIMIT 1) k ON TRUE"""


@router.get("/api/contacts/export/csv")
def contacts_export(req: Request, group_id: str = "", tag: str = "", relationship: str = "", consent: str = ""):
    c = ctx(req)
    need(c, "contacts.export")
    LIMIT.check(f"export:{c['org_id']}", 30, 3600)
    org = c["org_id"]
    where, args = _export_where(org, group_id, tag, relationship, consent)
    w = " AND ".join(where)
    with db.tenant(org) as cur:
        cur.execute(f"SELECT count(*) AS n {EXPORT_FROM} WHERE {w}", args)
        count = cur.fetchone()["n"]
        audit(cur, c, "contacts.exported", "contact", None,
              {"count": count, "filters": sorted(k for k, v in (("group_id", group_id), ("tag", tag), ("relationship", relationship),
                                                               ("consent", consent)) if v)}, req)

    def rows():
        buf = io.StringIO()
        wr = csv.writer(buf, lineterminator="\r\n")

        def flush() -> str:
            s = buf.getvalue()
            buf.seek(0)
            buf.truncate()
            return s
        wr.writerow(EXPORT_HEADER)
        yield "﻿" + flush()
        with db.tenant(org) as cur, cur.connection.cursor(name="ccm_contacts_export") as sc:
            sc.itersize = 500
            sc.execute(f"""SELECT c.email, c.first_name, c.last_name, c.salutation, c.organisation, c.locale, c.tags, c.relationship,
                                  c.source, coalesce(k.status, 'none') AS consent, k.at AS consent_at,
                                  EXISTS (SELECT 1 FROM ccm.suppressions s WHERE s.email_hash = ccm.email_hash(c.org_id, c.email_norm))
                                    AS suppressed, c.created_at
                             {EXPORT_FROM} WHERE {w} ORDER BY c.created_at, c.contact_id""", args)
            n = 0
            for r in sc:
                wr.writerow([csv_safe(x) for x in (
                    r["email"], r["first_name"], r["last_name"], r["salutation"], r["organisation"], r["locale"], "|".join(r["tags"] or []),
                    r["relationship"], r["source"], r["consent"], r["consent_at"].isoformat() if r["consent_at"] else "",
                    "yes" if r["suppressed"] else "no", r["created_at"].isoformat())])
                n += 1
                if n % 200 == 0:
                    yield flush()
        yield flush()

    name = f"contacts-{datetime.now(timezone.utc):%Y%m%d}.csv"
    return StreamingResponse(rows(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ================================================================= Einwilligung
CONSENT_COLS = "consent_id, purpose, status, method, at, text_version, host(ip_prefix) AS ip_prefix, evidence"


def _consent_view(cur, org_id: str, k: dict) -> dict:
    cur.execute(f"""SELECT {CONSENT_COLS} FROM ccm.consents WHERE contact_id = %s AND purpose = 'marketing'
                     ORDER BY at DESC, consent_id DESC""", (k["contact_id"],))
    items = cur.fetchall()
    cur.execute("SELECT ccm.marketing_allowed(%s, %s) AS ok", (org_id, k["contact_id"]))
    allowed = cur.fetchone()["ok"]
    cur.execute("SELECT reason, scope, at FROM ccm.suppressions WHERE email_hash = %s ORDER BY at", (_h(org_id, k["email_norm"]),))
    sup = cur.fetchall()
    cur.execute("""SELECT t.mail_id, t.text_version, t.created_at, t.expires_at, t.used_at, s.status AS mail_status, s.last_error AS mail_error
                     FROM ccm.consent_tokens t LEFT JOIN ccm.system_mails s ON s.mail_id = t.mail_id
                    WHERE t.contact_id = %s ORDER BY t.created_at DESC LIMIT 1""", (k["contact_id"],))
    doi = cur.fetchone()
    if doi:
        doi["state"] = ("confirmed" if doi["used_at"] else "expired" if doi["expires_at"] < datetime.now(timezone.utc) else "waiting")
    cur_ = items[0] if items else None
    return {"contact_id": k["contact_id"], "purpose": "marketing",
            "current": {"status": cur_["status"] if cur_ else "none", "at": cur_["at"] if cur_ else None,
                        "method": cur_["method"] if cur_ else None, "text_version": cur_["text_version"] if cur_ else None},
            "marketing_allowed": allowed, "suppressions": sup, "double_opt_in": doi, "items": items}


@router.get("/api/contacts/{contact_id}/consents")
def consents_get(req: Request, contact_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.read")
    with db.tenant(c["org_id"]) as cur:
        return _consent_view(cur, c["org_id"], _contact(cur, contact_id))


@router.post("/api/contacts/{contact_id}/consents", status_code=201)
def consents_record(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Einwilligung mit Nachweis erfassen (z. B. unterschriebenes Formular, nachweisbarer Import). Recht contacts.consent."""
    c = ctx(req)
    need(c, "contacts.consent")
    d = body_json(raw, 20_000)
    errs: dict = {}
    method = d.get("method")
    if method not in ("imported_evidence", "form"):
        errs["method"] = "invalid"
    if d.get("status", "granted") != "granted":
        errs["status"] = "invalid"
    tv = _str(d, "text_version", 1, 100, True, errs)
    note = _str(d, "note", 3, 500, True, errs)
    ref = _str(d, "evidence_ref", 1, 200, False, errs)
    at = datetime.now(timezone.utc)
    if d.get("obtained_at") is not None:
        try:
            at = datetime.fromisoformat(str(d["obtained_at"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            if at > datetime.now(timezone.utc) + timedelta(minutes=5) or at.year < 2000:
                errs["obtained_at"] = "invalid"
            # Uhrabweichung (bis 5 Minuten) tolerieren, aber nie in der Zukunft speichern: sonst „überholt“ die Einwilligung
            # einen späteren Widerruf (Status = jüngster Eintrag)
            at = min(at, datetime.now(timezone.utc))
        except ValueError:
            errs["obtained_at"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with db.tenant(c["org_id"]) as cur:
        k = _contact(cur, contact_id)
        # Nach einer Abmeldung nur per Double-Opt-in wieder anmelden (Trigger ccm.consents_guard prüft ebenso)
        if _unsubscribed(cur, c["org_id"], k):
            raise Fail(409, "requires_double_opt_in")
        evidence = {"note": note, "evidence_ref": ref, "recorded_by": str(c["user_id"]),
                    "recorded_at": datetime.now(timezone.utc).isoformat(), "obtained_at": at.isoformat()}
        cur.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, evidence)
                       VALUES (%s,%s,'marketing','granted',%s,%s,%s,%s) RETURNING consent_id""",
                    (c["org_id"], contact_id, at, method, tv, json.dumps(evidence)))
        cid = cur.fetchone()["consent_id"]
        audit(cur, c, "consent.recorded", "contact", str(contact_id), {"consent_id": str(cid), "method": method, "text_version": tv}, req)
        return _consent_view(cur, c["org_id"], k)


@router.post("/api/contacts/{contact_id}/consents/withdraw")
def consents_withdraw(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Widerruf (z. B. auf Wunsch per Telefon). Wirkt sofort; idempotent. Recht contacts.write."""
    c = ctx(req)
    need(c, "contacts.write")
    d = body_json(raw, 20_000)
    errs: dict = {}
    note = _str(d, "note", 0, 500, False, errs)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with db.tenant(c["org_id"]) as cur:
        k = _contact(cur, contact_id)
        cur.execute("SELECT ccm.consent_status(%s,%s,'marketing') AS s", (c["org_id"], contact_id))
        if cur.fetchone()["s"] in ("granted", "pending"):
            cur.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, ip_prefix, evidence)
                           VALUES (%s,%s,'marketing','withdrawn',clock_timestamp(),'manual_withdrawal',NULL,%s) RETURNING consent_id""",
                        (c["org_id"], contact_id, json.dumps({"note": note, "recorded_by": str(c["user_id"])})))
            cid = cur.fetchone()["consent_id"]
            audit(cur, c, "consent.withdrawn", "contact", str(contact_id), {"consent_id": str(cid)}, req)
        return _consent_view(cur, c["org_id"], k)


@router.post("/api/contacts/{contact_id}/consents/double-opt-in", status_code=202)
def consents_doi(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Bestätigungsanfrage (Double-Opt-in) senden. Legt eine Einwilligung 'pending' und ein Token (nur Hash, 7 Tage) an und reiht
    die Mail in ccm.system_mails ein (Versand im Worker). Recht contacts.consent."""
    c = ctx(req)
    need(c, "contacts.consent")
    d = body_json(raw, 20_000)
    errs: dict = {}
    tv = _str(d, "text_version", 1, 100, True, errs)
    if d.get("locale") is not None and _loc(d.get("locale")) is None:
        errs["locale"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    LIMIT.check(f"doi:{c['org_id']}", 200, 3600)
    org = c["org_id"]
    with db.tenant(org) as cur:
        k = _contact(cur, contact_id)
        cur.execute("SELECT sending_mode, default_locale FROM ccm.orgs WHERE org_id = %s", (org,))
        o = cur.fetchone()
        if o["sending_mode"] == "locked":
            raise Fail(403, "sending_locked")
        cur.execute("SELECT 1 FROM ccm.sender_identities WHERE is_default AND domain_status = 'verified'")
        if not cur.fetchone():
            raise Fail(403, "sending_locked")
        if o["sending_mode"] == "internal_only":
            cur.execute("SELECT 1 FROM ccm.test_recipients WHERE email_norm = %s", (k["email_norm"],))
            if not cur.fetchone():
                raise Fail(422, "send_blocked", {"blockers": [{"code": "recipient_not_allowed_in_test_mode", "count": 1}]})
        # Abmeldung (reason 'unsubscribed') blockiert die Bestätigungsanfrage nicht: nur so kann sich jemand wieder anmelden.
        # Bestätigt die Person, hebt ccm.doi_confirm die Abmeldesperre auf.
        cur.execute("SELECT reason FROM ccm.suppressions WHERE email_hash = %s AND reason <> 'unsubscribed' LIMIT 1",
                    (_h(org, k["email_norm"]),))
        s = cur.fetchone()
        if s:
            raise Fail(409, "suppressed", {"reason": s["reason"]})
        cur.execute("SELECT ccm.consent_status(%s,%s,'marketing') AS s", (org, contact_id))
        if cur.fetchone()["s"] == "granted":
            raise Fail(409, "consent_already_granted")
        cur.execute("SELECT 1 FROM ccm.consent_tokens WHERE contact_id = %s AND created_at > now() - interval '10 minutes'", (contact_id,))
        if cur.fetchone():
            raise Fail(429, "rate_limited", {"retry_after_seconds": 600})
        locale = _loc(d.get("locale")) or _loc(k["locale"]) or _loc(o["default_locale"]) or "en"
        mail_id = uuid.uuid4()
        th = doi_token_hash(doi_token(mail_id))
        cur.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, evidence)
                       VALUES (%s,%s,'marketing','pending',clock_timestamp(),'double_opt_in',%s,%s) RETURNING consent_id""",
                    (org, contact_id, tv, json.dumps({"requested_by": str(c["user_id"]), "mail_id": str(mail_id)})))
        consent_id = cur.fetchone()["consent_id"]
        cur.execute("""INSERT INTO ccm.consent_tokens(token_hash, org_id, contact_id, request_consent_id, mail_id, text_version, created_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING expires_at""", (th, org, contact_id, consent_id, mail_id, tv, c["user_id"]))
        expires = cur.fetchone()["expires_at"]
        cur.execute("""INSERT INTO ccm.system_mails(mail_id, org_id, to_email, kind, locale, payload, created_by)
                       VALUES (%s,%s,%s,'doi_confirm',%s,%s,%s)""",
                    (mail_id, org, k["email"], locale,
                     json.dumps({"contact_id": str(contact_id), "consent_id": str(consent_id), "text_version": tv}), c["user_id"]))
        audit(cur, c, "consent.doi_requested", "contact", str(contact_id), {"mail_id": str(mail_id), "text_version": tv, "locale": locale}, req)
    return {"mail_id": mail_id, "status": "queued", "expires_at": expires, "locale": locale}


# ================================================================= Kontaktdetail, Auskunft, Vergessen
@router.get("/api/contacts/{contact_id}/activity")
def contact_activity(req: Request, contact_id: uuid.UUID, limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    cur_ = dec_cursor(cursor)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        k = _contact(cur, contact_id)
        where, args = ["(r.contact_id = %s OR r.email_norm = %s)"], [contact_id, k["email_norm"]]
        if cur_:
            where.append("(r.updated_at, r.job_id) < (%s, %s::uuid)")
            args += list(cur_)
        # Kampagnenempfänger haben keine message_id (nur campaign_id): LEFT JOIN auf beide
        cur.execute(f"""SELECT r.message_id, r.campaign_id, coalesce(m.subject, ca.subject) AS subject, m.mode,
                               CASE WHEN r.campaign_id IS NOT NULL THEN 'marketing' ELSE m.classification END AS classification,
                               coalesce(m.state, ca.status) AS message_state, ca.name AS campaign_name, r.role, r.status, r.detail,
                               coalesce(m.queued_at, ca.started_at) AS queued_at, r.updated_at, r.job_id
                          FROM ccm.message_recipients r LEFT JOIN ccm.messages m ON m.message_id = r.message_id
                          LEFT JOIN ccm.campaigns ca ON ca.campaign_id = r.campaign_id
                         WHERE {' AND '.join(where)} ORDER BY r.updated_at DESC, r.job_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        last = rows[-1] if rows else None
        last_job = last["job_id"] if last else None     # Cursor: (updated_at, job_id), eindeutig auch ohne message_id
        for r in rows:
            r.pop("job_id")
        cur.execute("""SELECT count(*) FILTER (WHERE status = 'delivered') AS delivered, count(*) FILTER (WHERE status IN ('bounced','failed')) AS failed,
                              count(*) FILTER (WHERE status = 'complained') AS complained, count(*) AS total
                         FROM ccm.message_recipients WHERE contact_id = %s OR email_norm = %s""", (contact_id, k["email_norm"]))
        stats = cur.fetchone()
        cur.execute("""SELECT inbound_id, conversation_id, subject, received_at FROM ccm.inbound_messages
                        WHERE lower(from_email) = %s ORDER BY received_at DESC LIMIT 20""", (k["email_norm"],))
        inbound = cur.fetchall()
        cur.execute("""SELECT g.group_id, g.name FROM ccm.contact_group_members m JOIN ccm.contact_groups g USING (group_id)
                        WHERE m.contact_id = %s ORDER BY g.name""", (contact_id,))
        groups = cur.fetchall()
        consent = _consent_view(cur, c["org_id"], k)
        out = _contact_out(cur, [k], c["org_id"])[0]
    consent.pop("items")
    return {"contact": out, "groups": groups, "consent": consent, "stats": stats, "inbound": inbound,
            "messages": {"items": rows, "next_cursor": enc_cursor(last["updated_at"], last_job) if more else None}}


@router.get("/api/contacts/{contact_id}/data-export")
def contact_data_export(req: Request, contact_id: uuid.UUID):
    """Auskunft (Art. 15 DSGVO / Dekret 13/2023): alle gespeicherten Daten eines Kontakts als JSON-Datei. Recht contacts.export."""
    c = ctx(req)
    need(c, "contacts.export")
    org = c["org_id"]
    with db.tenant(org) as cur:
        k = _contact(cur, contact_id)
        cur.execute("""SELECT contact_id, email, first_name, last_name, salutation, organisation, locale, tags, relationship, source,
                              source_note, import_id, created_at, updated_at FROM ccm.contacts WHERE contact_id = %s""", (contact_id,))
        contact = cur.fetchone()
        cur.execute(f"SELECT {CONSENT_COLS} FROM ccm.consents WHERE contact_id = %s ORDER BY at, consent_id", (contact_id,))
        consents = cur.fetchall()
        cur.execute("""SELECT g.group_id, g.name, m.added_at FROM ccm.contact_group_members m JOIN ccm.contact_groups g USING (group_id)
                        WHERE m.contact_id = %s ORDER BY g.name""", (contact_id,))
        groups = cur.fetchall()
        cur.execute("SELECT reason, scope, at FROM ccm.suppressions WHERE email_hash = %s", (_h(org, k["email_norm"]),))
        sup = cur.fetchall()
        cur.execute("""SELECT r.message_id, r.campaign_id, coalesce(m.subject, ca.subject) AS subject, m.mode,
                              CASE WHEN r.campaign_id IS NOT NULL THEN 'marketing' ELSE m.classification END AS classification,
                              ca.name AS campaign_name, r.email, r.role, r.status, r.detail,
                              coalesce(m.queued_at, ca.started_at) AS queued_at, r.updated_at
                         FROM ccm.message_recipients r LEFT JOIN ccm.messages m ON m.message_id = r.message_id
                         LEFT JOIN ccm.campaigns ca ON ca.campaign_id = r.campaign_id
                        WHERE r.contact_id = %s OR r.email_norm = %s ORDER BY r.updated_at, r.job_id""", (contact_id, k["email_norm"]))
        messages = cur.fetchall()
        cur.execute("""SELECT inbound_id, subject, from_email, from_name, received_at FROM ccm.inbound_messages
                        WHERE lower(from_email) = %s ORDER BY received_at""", (k["email_norm"],))
        inbound = cur.fetchall()
        cur.execute("""SELECT mail_id, kind, locale, status, created_at, sent_at FROM ccm.system_mails
                        WHERE lower(to_email) = %s ORDER BY created_at""", (k["email_norm"],))
        sysm = cur.fetchall()
        cur.execute("SELECT display_name, legal_name, legal_address FROM ccm.orgs WHERE org_id = %s", (org,))
        o = cur.fetchone()
        cur.execute("SELECT ccm.privacy_export_extras(%s,%s) AS r", (org, contact_id))   # 199: bisher fehlende Bereiche
        extras = cur.fetchone()["r"]
        audit(cur, c, "contact.data_exported", "contact", str(contact_id),
              {"consents": len(consents), "messages": len(messages), "inbound": len(inbound)}, req)
    data = {"format": "ryhcc-mail.contact-export.v1", "exported_at": datetime.now(timezone.utc), "controller": dict(o, org_id=org),
            "contact": contact, "consents": consents, "groups": groups, "suppressions": sup, "messages_received": messages,
            "emails_sent_by_contact": inbound, "system_mails": sysm, **extras}
    return JSONResponse(jsonable_encoder(data),
                        headers={"Content-Disposition": f'attachment; filename="contact-{contact_id}.json"'})


@router.post("/api/contacts/{contact_id}/forget")
def contact_forget(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Kontakt vergessen (Löschung auf Verlangen). Bestätigung: confirm_email = Adresse des Kontakts. Optional suppress=true:
    Adresse vorher dauerhaft sperren (nur Hash). Recht contacts.delete."""
    c = ctx(req)
    need(c, "contacts.delete")
    d = body_json(raw, 20_000)
    suppress = d.get("suppress", False)
    if not isinstance(suppress, bool):
        raise Fail(422, "invalid", {"fields": {"suppress": "invalid"}})
    with db.tenant(c["org_id"]) as cur:
        k = _contact(cur, contact_id)
        if not isinstance(d.get("confirm_email"), str) or d["confirm_email"].strip().lower() != k["email_norm"]:
            raise Fail(422, "invalid", {"fields": {"confirm_email": "mismatch"}})
        if suppress:
            cur.execute("""INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
                           VALUES (%s,%s,'manual','all','forget') ON CONFLICT DO NOTHING""", (c["org_id"], _h(c["org_id"], k["email_norm"])))
        cur.execute("SELECT ccm.forget_contact(%s,%s,%s,%s) AS r", (c["org_id"], contact_id, c["user_id"], _ip(req)))
        res = cur.fetchone()["r"]
    return {"forgotten": True, "suppressed": suppress, "anonymised": res}


# ================================================================= Sperrliste
def _sup_cursor(r) -> str:
    return base64.urlsafe_b64encode(f"{r['at'].isoformat()}|{bytes(r['email_hash']).hex()}|{r['scope']}".encode()).decode()


def _sup_decode(c: str | None):
    if not c:
        return None
    try:
        at, h, scope = base64.urlsafe_b64decode(c.encode()).decode().split("|")
        return datetime.fromisoformat(at), bytes.fromhex(h), scope
    except (ValueError, TypeError):
        raise Fail(422, "invalid") from None


def _sup_item(r: dict) -> dict:
    h = bytes(r["email_hash"]).hex()
    src = r["source_event"] if r["source_event"] in ("unsubscribe_link", "manual", "import", "forget") else \
        ("provider" if r["reason"] in ("hard_bounce", "complaint") else "other")
    return {"ref": h, "hash_prefix": h[:12], "email": r.get("email"), "contact_id": r.get("contact_id"), "reason": r["reason"],
            "scope": r["scope"], "at": r["at"], "source": src, "removable": r["reason"] in ("manual", "unsubscribed")}


SUP_SELECT = """SELECT s.email_hash, s.reason, s.scope, s.at, s.source_event, k.contact_id, k.email
  FROM ccm.suppressions s
  LEFT JOIN (SELECT contact_id, email, ccm.email_hash(org_id, email_norm) AS h FROM ccm.contacts) k ON k.h = s.email_hash"""


@router.get("/api/suppressions")
def suppressions_list(req: Request, reason: str = "", scope: str = "", q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "contacts.read")
    where, args = ["TRUE"], []
    if reason:
        if reason not in ("hard_bounce", "complaint", "unsubscribed", "manual"):
            raise Fail(422, "invalid", {"fields": {"reason": "invalid"}})
        where.append("s.reason = %s"); args.append(reason)
    if scope:
        if scope not in ("all", "marketing"):
            raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
        where.append("s.scope = %s"); args.append(scope)
    if q:
        where.append("s.email_hash = %s"); args.append(_h(c["org_id"], q.strip().lower()))
    cur_ = _sup_decode(cursor)
    page_where, page_args = list(where), list(args)
    if cur_:
        page_where.append("(s.at, s.email_hash, s.scope) < (%s, %s, %s)")
        page_args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT count(*) AS n FROM ccm.suppressions s WHERE {' AND '.join(where)}", args)
        total = cur.fetchone()["n"]
        cur.execute(f"{SUP_SELECT} WHERE {' AND '.join(page_where)} ORDER BY s.at DESC, s.email_hash DESC, s.scope DESC LIMIT %s",
                    page_args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [_sup_item(r) for r in rows], "total": total, "next_cursor": _sup_cursor(rows[-1]) if more else None}


@router.post("/api/suppressions", status_code=201)
def suppressions_add(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "suppressions.manage")
    d = body_json(raw, 20_000)
    email = str(d.get("email") or "").strip()
    scope = d.get("scope", "all")
    errs = {}
    if not C.valid_email(email):
        errs["email"] = "invalid"
    if scope not in ("all", "marketing"):
        errs["scope"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    h = _h(c["org_id"], email.lower())
    with db.tenant(c["org_id"]) as cur:
        cur.execute("""INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event) VALUES (%s,%s,'manual',%s,'manual')
                       ON CONFLICT DO NOTHING RETURNING 1""", (c["org_id"], h, scope))
        created = cur.fetchone() is not None
        if created:
            # kein Hash-Präfix im Protokoll: wäre über bekannte Adressen rückrechenbar
            audit(cur, c, "suppression.added", "suppression", None, {"scope": scope, "reason": "manual"}, req)
        cur.execute(f"{SUP_SELECT} WHERE s.email_hash = %s AND s.scope = %s", (h, scope))
        item = _sup_item(cur.fetchone())
    return JSONResponse(jsonable_encoder({"created": created, "item": item}), status_code=201 if created else 200)


@router.post("/api/suppressions/remove")
def suppressions_remove(req: Request, raw: bytes = Depends(raw_body)):
    """Sperre aufheben: nur reason 'manual' oder 'unsubscribed', nur mit confirm=true. Beschwerden und harte Bounces nie.
    Eine aufgehobene Abmeldung erlaubt noch keinen Newsletter: dafür braucht es eine neue Einwilligung."""
    c = ctx(req)
    need(c, "suppressions.manage")
    d = body_json(raw, 20_000)
    errs = {}
    if d.get("confirm") is not True:
        errs["confirm"] = "required"
    scope = d.get("scope")
    if scope not in ("all", "marketing"):
        errs["scope"] = "invalid"
    h = None
    if isinstance(d.get("ref"), str) and re.fullmatch(r"[0-9a-f]{64}", d["ref"]):
        h = bytes.fromhex(d["ref"])
    elif isinstance(d.get("email"), str) and C.valid_email(d["email"].strip()):
        h = _h(c["org_id"], d["email"].strip().lower())
    else:
        errs["ref"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT reason FROM ccm.suppressions WHERE email_hash = %s AND scope = %s", (h, scope))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        if r["reason"] not in ("manual", "unsubscribed"):
            raise Fail(409, "suppression_not_removable", {"reason": r["reason"]})
        # Eine Abmeldung hebt nur die Person selbst auf: per bestätigtem Double-Opt-in nach der Abmeldung
        # (ccm.doi_confirm entfernt die Sperre dann selbst). Die Richtlinie app_delete_rules erzwingt das ebenso.
        cur.execute("DELETE FROM ccm.suppressions WHERE email_hash = %s AND scope = %s RETURNING 1", (h, scope))
        if not cur.fetchone():
            raise Fail(409, "requires_double_opt_in")
        audit(cur, c, "suppression.removed", "suppression", None, {"scope": scope, "reason": r["reason"]}, req)
    return {"removed": True}


@router.post("/api/suppressions/import")
def suppressions_import(req: Request, scope: str = "all", file: UploadFile = File(...)):
    """CSV mit Spalte email (Kopfzeile wie beim Kontaktimport). Alle gültigen Adressen werden mit reason 'manual' gesperrt."""
    c = ctx(req)
    need(c, "suppressions.manage")
    if scope not in ("all", "marketing"):
        raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
    LIMIT.check(f"supimport:{c['org_id']}", 20, 3600)
    data = file.file.read(csvimport.MAX_BYTES + 1)
    cols, rows = csvimport.parse(data)
    col = next(k for k, v in csvimport.suggest(cols).items() if v == "email")
    hashes, invalid = [], 0
    for r in rows:
        e = (r.get(col) or "").strip()
        if not C.valid_email(e):
            invalid += 1
            continue
        hashes.append(_h(c["org_id"], e.lower()))
    uniq = list(dict.fromkeys(hashes))
    with db.tenant(c["org_id"]) as cur:
        cur.execute("""INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event)
                       SELECT %s, h, 'manual', %s, 'import' FROM unnest(%s::bytea[]) h ON CONFLICT DO NOTHING""",
                    (c["org_id"], scope, uniq))
        added = cur.rowcount
        audit(cur, c, "suppression.imported", "suppression", None,
              {"added": added, "existing": len(uniq) - added, "invalid": invalid, "scope": scope}, req)
    return {"added": added, "already_suppressed": len(uniq) - added, "duplicates_in_file": len(hashes) - len(uniq), "invalid": invalid}


# ================================================================= Öffentliche Seiten (/u, /c)
PAGE_TEXT = {
    "en": {
        "lang": "English",
        "unsub_title": "Unsubscribe", "unsub_btn": "Unsubscribe",
        "unsub_q_marketing": "Do you no longer want to receive newsletters and promotional emails from {org} at {email}?",
        "unsub_q_all": "Do you no longer want to receive any emails from {org} at {email}?",
        "unsub_done_title": "You have been unsubscribed",
        "unsub_done_marketing": "{email} will no longer receive newsletters or promotional emails from {org}.",
        "unsub_done_all": "{email} will no longer receive emails from {org}.",
        "unsub_mistake": "If this was a mistake, please contact {org} directly.",
        "doi_title": "Confirm your subscription", "doi_btn": "Confirm",
        "doi_q": "Please confirm that you want to receive news and information by email from {org}. You can unsubscribe at any time using the link in every email.",
        "doi_version": "Consent text version: {v}",
        "doi_done_title": "Thank you!", "doi_done": "Your subscription to emails from {org} is confirmed. You can unsubscribe at any time using the link in every email.",
        "doi_used_title": "Already confirmed", "doi_used": "This confirmation link has already been used.",
        "doi_expired_title": "Link expired", "doi_expired": "This confirmation link has expired. Please ask {org} to send you a new one.",
        "invalid_title": "Link not valid", "invalid": "This link is not valid. Please check that you copied the complete link.",
    },
    "de": {
        "lang": "Deutsch",
        "unsub_title": "Abmelden", "unsub_btn": "Abmelden",
        "unsub_q_marketing": "Möchten Sie unter {email} keine Newsletter und Werbe-E-Mails von {org} mehr erhalten?",
        "unsub_q_all": "Möchten Sie unter {email} keine E-Mails von {org} mehr erhalten?",
        "unsub_done_title": "Sie wurden abgemeldet",
        "unsub_done_marketing": "{email} erhält keine Newsletter und Werbe-E-Mails von {org} mehr.",
        "unsub_done_all": "{email} erhält keine E-Mails von {org} mehr.",
        "unsub_mistake": "War das ein Versehen? Bitte wenden Sie sich direkt an {org}.",
        "doi_title": "Anmeldung bestätigen", "doi_btn": "Bestätigen",
        "doi_q": "Bitte bestätigen Sie, dass Sie Neuigkeiten und Informationen von {org} per E-Mail erhalten möchten. Sie können sich jederzeit über den Link in jeder E-Mail abmelden.",
        "doi_version": "Version des Einwilligungstextes: {v}",
        "doi_done_title": "Vielen Dank!", "doi_done": "Ihre Anmeldung für E-Mails von {org} ist bestätigt. Sie können sich jederzeit über den Link in jeder E-Mail abmelden.",
        "doi_used_title": "Bereits bestätigt", "doi_used": "Dieser Bestätigungslink wurde bereits verwendet.",
        "doi_expired_title": "Link abgelaufen", "doi_expired": "Dieser Bestätigungslink ist abgelaufen. Bitten Sie {org} um einen neuen Link.",
        "invalid_title": "Link ungültig", "invalid": "Dieser Link ist ungültig. Bitte prüfen Sie, ob Sie den vollständigen Link kopiert haben.",
    },
    "vi": {
        "lang": "Tiếng Việt",
        "unsub_title": "Hủy đăng ký", "unsub_btn": "Hủy đăng ký",
        "unsub_q_marketing": "Bạn không muốn nhận bản tin và email quảng cáo từ {org} tại {email} nữa?",
        "unsub_q_all": "Bạn không muốn nhận bất kỳ email nào từ {org} tại {email} nữa?",
        "unsub_done_title": "Bạn đã hủy đăng ký",
        "unsub_done_marketing": "{email} sẽ không còn nhận bản tin hoặc email quảng cáo từ {org}.",
        "unsub_done_all": "{email} sẽ không còn nhận email từ {org}.",
        "unsub_mistake": "Nếu đây là nhầm lẫn, vui lòng liên hệ trực tiếp với {org}.",
        "doi_title": "Xác nhận đăng ký", "doi_btn": "Xác nhận",
        "doi_q": "Vui lòng xác nhận rằng bạn muốn nhận tin tức và thông tin qua email từ {org}. Bạn có thể hủy đăng ký bất cứ lúc nào bằng liên kết trong mỗi email.",
        "doi_version": "Phiên bản nội dung đồng ý: {v}",
        "doi_done_title": "Cảm ơn bạn!", "doi_done": "Bạn đã xác nhận đăng ký nhận email từ {org}. Bạn có thể hủy đăng ký bất cứ lúc nào bằng liên kết trong mỗi email.",
        "doi_used_title": "Đã xác nhận", "doi_used": "Liên kết xác nhận này đã được sử dụng.",
        "doi_expired_title": "Liên kết đã hết hạn", "doi_expired": "Liên kết xác nhận này đã hết hạn. Vui lòng đề nghị {org} gửi lại liên kết mới.",
        "invalid_title": "Liên kết không hợp lệ", "invalid": "Liên kết này không hợp lệ. Vui lòng kiểm tra xem bạn đã sao chép đầy đủ liên kết chưa.",
    },
}

PAGE_CSS = """*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#1d2433;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:560px;margin:6vh auto;padding:0 16px}.card{background:#fff;border-radius:10px;border-top:4px solid var(--brand);padding:28px 24px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.org{display:flex;align-items:center;gap:12px;margin-bottom:18px;font-weight:600}.org img{max-height:48px;max-width:180px}
h1{font-size:1.4rem;margin:0 0 12px}p{margin:0 0 14px}button{background:var(--brand);color:#fff;border:0;border-radius:6px;padding:12px 22px;font:inherit;font-weight:600;cursor:pointer}
button:focus-visible,a:focus-visible{outline:3px solid #1d2433;outline-offset:2px}.small{font-size:.85rem;color:#6b7385}
footer{margin-top:16px;font-size:.8rem;color:#6b7385}footer a{color:#6b7385;margin-right:10px}"""


def _pick_lang(req: Request, explicit: str | None, contact_locale: str | None, org: dict | None) -> str:
    l_ = _loc(explicit) or _loc(contact_locale)
    if l_:
        return l_
    best = []
    for part in (req.headers.get("accept-language") or "").split(",")[:20]:
        tag, _, q = part.strip().partition(";")
        try:
            qv = float(q.strip()[2:]) if q.strip().startswith("q=") else 1.0
        except ValueError:
            qv = 0.0
        if _loc(tag):
            best.append((qv, _loc(tag)))
    if best:
        return max(best, key=lambda x: x[0])[1]
    return _loc((org or {}).get("default_locale")) or "en"


def _mask(email: str) -> str:
    local, _, dom = email.partition("@")
    return (local[:1] + "***@" + dom) if local else email


def _page(org: dict | None, lang: str, title: str, paras: list[str], button: str | None = None, small: str | None = None,
          status: int = 200, path: str = "", extra: str = "") -> HTMLResponse:
    """extra: bereits escaptes HTML (z. B. Widerspruch gegen Öffnungs-/Klickmessung aus ccm.tracking.optout_html)."""
    e = html.escape
    nonce = secrets.token_urlsafe(16)
    color = (org or {}).get("primary_color") or "#0a7fd6"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#0a7fd6"
    head = ""
    if org:
        logo = f'<img src="/brand/{e(org["org_id"])}/logo.png" alt="">' if org.get("has_logo") else ""
        head = f'<div class="org">{logo}<span>{e(org["display_name"])}</span></div>'
    body = "".join(f"<p>{e(p)}</p>" for p in paras)
    if button:
        body += (f'<form method="post" action="{e(path)}"><input type="hidden" name="lang" value="{e(lang)}">'
                 f'<button type="submit">{e(button)}</button></form>')
    if small:
        body += f'<p class="small">{e(small)}</p>'
    body += extra
    legal = " · ".join(e(x) for x in ((org or {}).get("legal_name"), (org or {}).get("legal_address")) if x)
    langs = " ".join(f'<a href="{e(path)}?lang={k}" lang="{k}">{e(v["lang"])}</a>' for k, v in PAGE_TEXT.items()) if path else ""
    doc = (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<meta name="robots" content="noindex,nofollow"><title>{e(title)}</title>'
           f'<style nonce="{nonce}">:root{{--brand:{color}}}{PAGE_CSS}</style></head>'
           f'<body><main><div class="card">{head}<h1>{e(title)}</h1>{body}</div>'
           f'<footer>{legal}{"<br>" if legal and langs else ""}{langs}</footer></main></body></html>')
    r = HTMLResponse(doc, status_code=status)
    # wird von _PublicPages als Content-Security-Policy gesetzt (die allgemeine Middleware setzt default-src 'none')
    r.headers["X-CCM-Page-CSP"] = (f"default-src 'none'; style-src 'nonce-{nonce}'; img-src 'self'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'")
    return r


def _invalid(req: Request, status: int = 404) -> HTMLResponse:
    lang = _pick_lang(req, req.query_params.get("lang"), None, None)
    t = PAGE_TEXT[lang]
    return _page(None, lang, t["invalid_title"], [t["invalid"]], status=status)


def _public_org(org_id: str) -> dict | None:
    if not ORG_RE.match(org_id or ""):
        return None
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.public_org(%s)", (org_id,))
        return cur.fetchone()


def _form(raw: bytes) -> dict:
    if len(raw) > 4096:
        raise Fail(413, "too_large")
    try:
        q = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=10)
    except ValueError:
        return {}
    return {k: v[0] for k, v in q.items() if v}


def _unsub_email(org_id: str, scope: str, ref: str, tok: str) -> str | None:
    if scope not in unsub.SCOPES or not ORG_RE.match(org_id) or len(ref) > 400 or not TOKEN_RE.match(tok or ""):
        return None
    try:
        email = unsub.decode_ref(ref)
    except (ValueError, UnicodeDecodeError):
        return None
    if email != email.strip().lower() or not C.valid_email(email):
        return None
    return email if unsub.verify(org_id, email, scope, tok) else None


@router.get("/u/{org_id}/{scope}/{ref}/{tok}", include_in_schema=False)
def unsubscribe_page(req: Request, org_id: str, scope: str, ref: str, tok: str):
    LIMIT.check(f"pub:{_ip(req)}", 60, 300)
    email = _unsub_email(org_id, scope, ref, tok)
    o = _public_org(org_id) if email else None
    if not o:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.unsub_state(%s,%s,%s)", (org_id, email, scope))
        st = cur.fetchone()
    lang = _pick_lang(req, req.query_params.get("lang"), st["contact_locale"], o)
    t, path = PAGE_TEXT[lang], req.url.path
    v = {"org": o["display_name"], "email": _mask(email)}
    from .tracking import optout_html          # Widerspruch gegen Öffnungs-/Klickmessung (nur wenn die Organisation misst)
    extra = optout_html(org_id, email, path, lang, o["display_name"], _mask(email))
    if st["suppressed"]:
        return _page(o, lang, t["unsub_done_title"], [t[f"unsub_done_{scope}"].format(**v), t["unsub_mistake"].format(**v)], path=path,
                     extra=extra)
    return _page(o, lang, t["unsub_title"], [t[f"unsub_q_{scope}"].format(**v)], button=t["unsub_btn"], path=path, extra=extra)


@router.post("/u/{org_id}/{scope}/{ref}/{tok}", include_in_schema=False)
def unsubscribe_post(req: Request, org_id: str, scope: str, ref: str, tok: str, raw: bytes = Depends(raw_body)):
    """RFC 8058 One-Click (Body List-Unsubscribe=One-Click) und Formular der Seite. Ohne Sitzung, ohne CSRF-Header; das Token
    ist die Berechtigung. Antwort immer 200 bei gültigem Token, auch bei Wiederholung."""
    LIMIT.check(f"pub:{_ip(req)}", 60, 300)
    form = _form(raw)
    email = _unsub_email(org_id, scope, ref, tok)
    o = _public_org(org_id) if email else None
    if not o:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT ccm.unsubscribe_apply(%s,%s,%s,%s) AS r", (org_id, email, scope, _ip(req)))
        cur.fetchone()
        cur.execute("SELECT * FROM ccm.unsub_state(%s,%s,%s)", (org_id, email, scope))
        st = cur.fetchone()
    lang = _pick_lang(req, form.get("lang"), st["contact_locale"], o)
    t = PAGE_TEXT[lang]
    v = {"org": o["display_name"], "email": _mask(email)}
    from .tracking import optout_html
    return _page(o, lang, t["unsub_done_title"], [t[f"unsub_done_{scope}"].format(**v), t["unsub_mistake"].format(**v)],
                 path=req.url.path, extra=optout_html(org_id, email, req.url.path, lang, o["display_name"], _mask(email)))


def _doi_hash(tok: str) -> bytes | None:
    return doi_token_hash(tok) if TOKEN_RE.match(tok or "") else None


@router.get("/c/{org_id}/{tok}", include_in_schema=False)
def doi_page(req: Request, org_id: str, tok: str):
    """Zeigt nur die Frage; bestätigt wird per POST (Link-Scanner in Postfächern rufen GET automatisch auf)."""
    LIMIT.check(f"pub:{_ip(req)}", 60, 300)
    th = _doi_hash(tok)
    o = _public_org(org_id) if th else None
    if not o:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.doi_state(%s,%s)", (org_id, th))
        st = cur.fetchone()
    if not st:
        return _invalid(req)
    return _doi_render(req, o, st["state"], st["contact_locale"], st["text_version"], req.query_params.get("lang"))


@router.post("/c/{org_id}/{tok}", include_in_schema=False)
def doi_post(req: Request, org_id: str, tok: str, raw: bytes = Depends(raw_body)):
    LIMIT.check(f"pub:{_ip(req)}", 60, 300)
    form = _form(raw)
    th = _doi_hash(tok)
    o = _public_org(org_id) if th else None
    if not o:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT ccm.doi_confirm(%s,%s,%s) AS r", (org_id, th, _ip(req)))
        res = cur.fetchone()["r"]
        cur.execute("SELECT * FROM ccm.doi_state(%s,%s)", (org_id, th))
        st = cur.fetchone()
    if res is None or not st:
        return _invalid(req)
    return _doi_render(req, o, "confirmed" if res == "confirmed" else res, st["contact_locale"], st["text_version"], form.get("lang"))


def _doi_render(req: Request, o: dict, state: str, contact_locale: str | None, text_version: str, explicit: str | None) -> HTMLResponse:
    lang = _pick_lang(req, explicit, contact_locale, o)
    t, path = PAGE_TEXT[lang], req.url.path
    v = {"org": o["display_name"]}
    if state == "valid":
        return _page(o, lang, t["doi_title"], [t["doi_q"].format(**v)], button=t["doi_btn"],
                     small=t["doi_version"].format(v=text_version), path=path)
    if state == "confirmed":
        return _page(o, lang, t["doi_done_title"], [t["doi_done"].format(**v)], path=path)
    if state == "used":
        return _page(o, lang, t["doi_used_title"], [t["doi_used"]], path=path)
    return _page(o, lang, t["doi_expired_title"], [t["doi_expired"].format(**v)], status=410, path=path)


# ---------------------------------------------------------------- Middleware für /u, /c und /e
class _PublicPages:
    """Öffentliche, tokengebundene Seiten: Mail-Programme (RFC 8058) und Formulare schicken weder X-CCM-Request noch eine passende
    Origin (Referrer-Policy no-referrer -> Origin: null). Das Token in der URL ist die Berechtigung, Sitzungs-Cookies werden hier
    nicht ausgewertet; deshalb wird der CSRF-Schutz der API für genau diese Pfade neutralisiert und die Seiten-CSP gesetzt."""

    def __init__(self, app):      # Starlette übergibt die innere App (je nach Version auch als Schlüsselwort 'app')
        self.inner = app

    async def __call__(self, scope, receive, send):
        p = scope.get("path", "") if scope.get("type") == "http" else ""
        if not (p.startswith("/u/") or p.startswith("/c/") or p.startswith("/e/")):   # /e/: Veranstaltungs-Rückmeldung (r_events)
            return await self.inner(scope, receive, send)
        hdrs = [(k, v) for k, v in scope.get("headers", []) if k not in (b"origin", b"x-ccm-request", b"cookie")]
        scope = dict(scope, headers=hdrs + [(b"x-ccm-request", b"1")])

        async def send2(msg):
            if msg.get("type") == "http.response.start":
                h = list(msg.get("headers", []))
                page = next((v for k, v in h if k.lower() == b"x-ccm-page-csp"), None)
                if page is not None:
                    h = [(k, v) for k, v in h if k.lower() not in (b"x-ccm-page-csp", b"content-security-policy")]
                    h.append((b"content-security-policy", page))
                    msg = dict(msg, headers=h)
            await send(msg)
        await self.inner(scope, receive, send2)


app.add_middleware(_PublicPages)
