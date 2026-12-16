"""Strang Webmail-Gateway: Business-Postfächer (Mailcow/Dovecot) in RyhCC Mail lesen, ordnen, suchen und senden.
Vertrag: api/fragments/webmail.yaml · Architektur, Sicherheit, Grenzen: docs/WEBMAIL.md.

- Mandant nur aus der Sitzung; Postfach-Rechte aus ccm.mailboxes/mailbox_members (Migration 110) werden VOR jedem Zugriff
  auf den Mailserver geprüft. Der Mailserver wird mit einem Dovecot-Master-Benutzer angesprochen (core/ccm/imapgw.py).
- Ohne konfigurierten Mailserver (CCM_IMAP_*) liefern alle Aufrufe, die den Mailserver brauchen, 503 mail_infrastructure_pending.
  Reine Steuerdaten (Einstellungen, Etiketten, Postfachliste, Push-Abos) funktionieren auch ohne.
- Keine Mailinhalte in der Datenbank – Ausnahme: der verschlüsselte Postausgang bis zum Versand (Rückgängig/geplant).
- Rollen: webmail.use (alle Rollen: lesen, Markierungen, verschieben, Snooze), webmail.send (owner/admin/sender: senden,
  Entwürfe, Regeln/Abwesenheit/Weiterleitung, Quarantäne-Freigabe, Spam-Schwellen), webmail.admin (owner/admin: Einstellungen,
  Etiketten der Organisation). Zusätzlich je Postfach: read / send (Senden-als) / manage.
- Marketing/Newsletter laufen NIE über diesen Weg (Empfänger- und Ratenlimits je Postfach; Massenversand → Kampagnen/Resend).
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse

from . import content as C
from . import db, imapgw, mailcow, searchq
from . import webmail_mime as M
from . import webmail_sieve as S
from .app import LIMIT, Fail, addr_list, audit, body_json, ctx, lim, need, raw_body
from .imapgw import GatewayError
from .mailcow import MailcowError
from .security import seal, unseal
from .webmail_mailcow import WebmailMailcow

def _nocache(response: Response):
    """Mailinhalte nie in Browser-/Proxy-Caches (Regel: keine dauerhafte Speicherung vertraulicher Inhalte im Browser)."""
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


NOCACHE = {"Cache-Control": "no-store, private", "Pragma": "no-cache"}
router = APIRouter(dependencies=[Depends(_nocache)])
P = "/api/webmail"
MBP = P + "/mailboxes/{mailbox_id}"
FP = MBP + "/folders/{folder_id}"

DEFAULTS = {"undo_seconds": 10, "max_recipients": 50, "max_external_recipients": 30, "mailbox_hourly_limit": 100,
            "mailbox_daily_limit": 500}
MAX_HTML = 500_000
MAX_ATTACHMENTS = 20
MAX_MESSAGE_BYTES = 25 * 1024 * 1024
MAX_SCHEDULE_DAYS = 30
MAX_UIDS = 500
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_EMAIL = re.compile(r"^[a-z0-9._%+'-]{1,64}@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_FID = re.compile(r"^[A-Za-z0-9_-]{1,700}$")
_HDR = re.compile(r"^[A-Za-z0-9-]{1,60}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_PUSH_HOSTS = re.compile(r"^(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|push\.services\.mozilla\.com|"
                         r"[a-z0-9.-]+\.push\.apple\.com|[a-z0-9.-]+\.notify\.windows\.com)$")
SORTS = {"arrival": "ARRIVAL", "date": "DATE", "from": "FROM", "subject": "SUBJECT", "size": "SIZE"}


# =====================================================================================================
# Allgemeine Hilfen
# =====================================================================================================
def _invalid(field: str, reason: str = "invalid"):
    raise Fail(422, "invalid", {"fields": {field: reason}})


def _infra():
    if not imapgw.available():
        raise Fail(503, "mail_infrastructure_pending")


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


def _str(d: dict, key: str, maxlen: int, required: bool = False, multiline: bool = False) -> str | None:
    v = d.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            _invalid(key, "required")
        return None
    if not isinstance(v, str) or len(v) > maxlen:
        _invalid(key)
    bad = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]") if multiline else _CTRL
    if bad.search(v):
        _invalid(key)
    return v.strip() if not multiline else v


def _int(d: dict, key: str, lo: int, hi: int, default=None):
    v = d.get(key, default)
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        _invalid(key)
    return v


def _ts(v, field: str) -> datetime:
    if not isinstance(v, str):
        _invalid(field)
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        _invalid(field)
    if t.tzinfo is None:
        _invalid(field, "timezone_required")
    return t


def _date(v, field: str) -> date | None:
    if v is None:
        return None
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        _invalid(field)


def fid_of(name: str) -> str:
    return base64.urlsafe_b64encode(name.encode("utf-8")).decode().rstrip("=")


def folder_of(fid: str) -> str:
    if not isinstance(fid, str) or not _FID.match(fid):
        raise Fail(404, "folder_not_found")
    try:
        name = base64.urlsafe_b64decode(fid + "=" * (-len(fid) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise Fail(404, "folder_not_found") from None
    if not name or len(name) > 500 or _CTRL.search(name):
        raise Fail(404, "folder_not_found")
    return name


def _folder_name(v, field: str, delimiter: str = "/") -> str:
    if not isinstance(v, str):
        _invalid(field)
    n = v.strip()
    if not 1 <= len(n) <= 200 or _CTRL.search(n) or any(ch in n for ch in "*%") or n.upper() == "INBOX":
        _invalid(field)
    if delimiter and (n.startswith(delimiter) or n.endswith(delimiter) or (delimiter * 2) in n):
        _invalid(field)
    return n


def _uids(v, maxn: int = MAX_UIDS) -> list[int]:
    if not isinstance(v, list) or not 1 <= len(v) <= maxn:
        _invalid("uids")
    out = []
    for u in v:
        if not isinstance(u, int) or isinstance(u, bool) or not 1 <= u <= 4294967295:
            _invalid("uids")
        out.append(u)
    return sorted(set(out))


_GW = {"folder_not_found": (404, "folder_not_found"), "not_found": (404, "not_found"), "folder_exists": (409, "folder_exists"),
       "not_configured": (503, "mail_infrastructure_pending"), "message_too_large": (413, "message_too_large"),
       "invalid_argument": (422, "invalid"), "invalid_uid": (422, "invalid"), "invalid_flag": (422, "invalid"),
       "bad_folder_name": (422, "invalid")}


def _gw_fail(e: GatewayError) -> Fail:
    if e.code in _GW:
        st, code = _GW[e.code]
        return Fail(st, code)
    return Fail(502, "mail_server_error", {"code": e.code})


@contextmanager
def _store(address: str):
    try:
        s = imapgw.open_store(address)
    except GatewayError as e:
        raise _gw_fail(e) from None
    try:
        yield s
    except GatewayError as e:
        raise _gw_fail(e) from None
    finally:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass


def _enc(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).decode()


def _dec(c: str) -> dict:
    try:
        d = json.loads(base64.urlsafe_b64decode(c.encode()))
        if not isinstance(d, dict):
            raise ValueError
        return d
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}}) from None


# =====================================================================================================
# Postfächer und Rechte
# =====================================================================================================
MB_SQL = """SELECT m.mailbox_id, m.address, m.display_name, m.kind, m.owner_user_id, m.status, m.sync_state, m.mailcow_synced_at,
                   m.forward_to, d.domain, d.status AS domain_status
              FROM ccm.mailboxes m JOIN ccm.mail_domains d ON d.domain_id = m.domain_id
             WHERE m.status <> 'deleted'"""


def _rights(cur, c: dict, mb: dict) -> dict:
    perms = c["permissions"]
    if mb["kind"] == "personal":
        own = str(mb["owner_user_id"]) == str(c["user_id"])
        r = {"read": own, "send": own, "manage": own}
    else:
        cur.execute("SELECT can_read, can_send_as, can_manage FROM ccm.mailbox_members WHERE mailbox_id = %s AND user_id = %s",
                    (mb["mailbox_id"], c["user_id"]))
        m = cur.fetchone() or {}
        rd = bool(m.get("can_read"))
        r = {"read": rd, "send": rd and bool(m.get("can_send_as")), "manage": rd and bool(m.get("can_manage"))}
    r["read"] = r["read"] and "webmail.use" in perms
    r["send"] = r["send"] and r["read"] and "webmail.send" in perms
    r["manage"] = r["manage"] and r["read"] and "webmail.send" in perms   # Regeln/Weiterleitung können Mail auslösen
    return r


def _ready(mb: dict) -> bool:
    return mb["status"] == "active" and mb["mailcow_synced_at"] is not None and mb["domain_status"] != "suspended"


def _access(cur, c: dict, mailbox_id, want: str = "read", ready: bool = True) -> dict:
    need(c, "webmail.use")
    cur.execute(MB_SQL + " AND m.mailbox_id = %s", (str(mailbox_id),))
    mb = cur.fetchone()
    if not mb:
        raise Fail(404, "not_found")
    r = _rights(cur, c, mb)
    if not r["read"] or not r[want]:
        raise Fail(403, "forbidden")
    if ready and not _ready(mb):
        raise Fail(409, "mailbox_not_ready", {"status": mb["status"], "sync_state": mb["sync_state"]})
    mb = dict(mb)
    mb["rights"] = r
    return mb


def _watch(cur, c: dict, mailbox_id):
    cur.execute("""INSERT INTO ccm.webmail_watch(org_id, mailbox_id, user_id) VALUES (%s,%s,%s)
                   ON CONFLICT (mailbox_id, user_id) DO UPDATE SET last_seen_at = now()
                   WHERE ccm.webmail_watch.last_seen_at < now() - interval '30 seconds'""", (c["org_id"], mailbox_id, c["user_id"]))
    cur.execute("INSERT INTO ccm.webmail_poll(org_id, mailbox_id) VALUES (%s,%s) ON CONFLICT (mailbox_id) DO NOTHING",
                (c["org_id"], mailbox_id))


def _own_addresses(cur, mb: dict) -> set[str]:
    cur.execute("SELECT address FROM ccm.mail_aliases WHERE %s = ANY (target_mailbox_ids) AND status = 'active'", (mb["mailbox_id"],))
    return {mb["address"].lower()} | {r["address"].lower() for r in cur.fetchall()}


def _own_domains(cur) -> set[str]:
    cur.execute("SELECT domain FROM ccm.mail_domains WHERE deleted_at IS NULL")
    return {r["domain"] for r in cur.fetchall()}


def _settings(cur, org: str) -> dict:
    cur.execute("""SELECT undo_seconds, max_recipients, max_external_recipients, mailbox_hourly_limit, mailbox_daily_limit
                     FROM ccm.webmail_settings WHERE org_id = %s""", (org,))
    return cur.fetchone() or dict(DEFAULTS)


def _kwmap(cur) -> dict[str, str]:
    cur.execute("SELECT tag_id, keyword FROM ccm.webmail_tags")
    return {r["keyword"].lower(): str(r["tag_id"]) for r in cur.fetchall()}


def _tag_keyword(cur, tag_id) -> str:
    cur.execute("SELECT keyword FROM ccm.webmail_tags WHERE tag_id = %s", (_uuid(tag_id, "tag_id"),))
    r = cur.fetchone()
    if not r:
        _invalid("tag_id", "unknown_tag")
    return r["keyword"]


# =====================================================================================================
# Status, Einstellungen, Etiketten
# =====================================================================================================
@router.get(P + "/status")
def status(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    import os
    with db.tenant(c["org_id"]) as cur:
        st = _settings(cur, c["org_id"])
    return {"state": "ready" if imapgw.available() else "mail_infrastructure_pending",
            "imap": imapgw.available(), "sieve": S.available(), "quarantine": mailcow.configured(),
            "push": bool((os.environ.get("CCM_VAPID_PUBLIC_KEY") or "").strip()), "settings": st,
            "limits": {"max_html_chars": MAX_HTML, "max_attachments": MAX_ATTACHMENTS, "max_message_bytes": MAX_MESSAGE_BYTES,
                       "max_schedule_days": MAX_SCHEDULE_DAYS, "max_uids_per_action": MAX_UIDS}}


@router.get(P + "/settings")
def settings_get(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        return _settings(cur, c["org_id"])


@router.patch(P + "/settings")
def settings_patch(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "webmail.admin")
    d = body_json(raw)
    sets = {}
    for k, lo, hi in (("undo_seconds", 5, 30), ("max_recipients", 1, 100), ("max_external_recipients", 0, 100),
                      ("mailbox_hourly_limit", 1, 2000), ("mailbox_daily_limit", 1, 10000)):
        if k in d:
            sets[k] = _int(d, k, lo, hi)
            if sets[k] is None:
                _invalid(k)
    with db.tenant(c["org_id"]) as cur:
        cur_ = {**_settings(cur, c["org_id"]), **sets}
        if cur_["max_external_recipients"] > cur_["max_recipients"]:
            _invalid("max_external_recipients", "above_max_recipients")
        if cur_["mailbox_daily_limit"] < cur_["mailbox_hourly_limit"]:
            _invalid("mailbox_daily_limit", "below_hourly")
        cols = list(DEFAULTS)
        cur.execute(f"""INSERT INTO ccm.webmail_settings(org_id, {', '.join(cols)}, updated_by) VALUES (%s, {', '.join(['%s'] * len(cols))}, %s)
                        ON CONFLICT (org_id) DO UPDATE SET {', '.join(f'{k} = EXCLUDED.{k}' for k in cols)},
                               updated_by = EXCLUDED.updated_by, updated_at = now()""",
                    (c["org_id"], *[cur_[k] for k in cols], c["user_id"]))
        audit(cur, c, "webmail.settings", "org", c["org_id"], {"fields": sorted(sets)}, req)
        return _settings(cur, c["org_id"])


TAG_COLS = "tag_id, name, color, keyword, created_at, updated_at"


@router.get(P + "/tags")
def tags_list(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {TAG_COLS} FROM ccm.webmail_tags ORDER BY lower(name)")
        return {"items": cur.fetchall(), "next_cursor": None}


def _tag_input(d: dict, partial: bool) -> dict:
    out = {}
    if not partial or "name" in d:
        out["name"] = _str(d, "name", 40, required=True)
    if "color" in d or not partial:
        col = d.get("color", "#6b7385")
        if not isinstance(col, str) or not _COLOR.match(col):
            _invalid("color")
        out["color"] = col.lower()
    return out


@router.post(P + "/tags", status_code=201)
def tags_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "webmail.admin")
    v = _tag_input(body_json(raw), False)
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.webmail_tags")
        if cur.fetchone()["n"] >= 100:
            raise Fail(429, "limit_reached", {"kind": "tags", "limit": 100})
        try:
            cur.execute(f"""INSERT INTO ccm.webmail_tags(org_id, name, color, keyword, created_by) VALUES (%s,%s,%s,%s,%s)
                            RETURNING {TAG_COLS}""", (c["org_id"], v["name"], v["color"], "$ccm_" + secrets.token_hex(4), c["user_id"]))
        except Fail as e:
            if e.code == "conflict":
                raise Fail(409, "tag_exists") from None
            raise
        t = cur.fetchone()
        audit(cur, c, "webmail.tag_created", "webmail_tag", str(t["tag_id"]), None, req)
        return t


@router.patch(P + "/tags/{tag_id}")
def tags_patch(req: Request, tag_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "webmail.admin")
    v = _tag_input(body_json(raw), True)
    with db.tenant(c["org_id"]) as cur:
        if v:
            cur.execute(f"UPDATE ccm.webmail_tags SET {', '.join(f'{k} = %s' for k in v)}, updated_at = now() WHERE tag_id = %s",
                        (*v.values(), tag_id))
        cur.execute(f"SELECT {TAG_COLS} FROM ccm.webmail_tags WHERE tag_id = %s", (tag_id,))
        t = cur.fetchone()
        if not t:
            raise Fail(404, "not_found")
        audit(cur, c, "webmail.tag_updated", "webmail_tag", str(tag_id), {"fields": sorted(v)}, req)
        return t


@router.delete(P + "/tags/{tag_id}", status_code=204)
def tags_delete(req: Request, tag_id: uuid.UUID):
    c = ctx(req)
    need(c, "webmail.admin")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.webmail_tags WHERE tag_id = %s RETURNING tag_id", (tag_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "webmail.tag_deleted", "webmail_tag", str(tag_id), None, req)
    return Response(status_code=204)


# =====================================================================================================
# Postfächer
# =====================================================================================================
def _signature(cur, c: dict, mailbox_id) -> dict | None:
    cur.execute("""SELECT s.signature_id, s.name, s.body_html FROM ccm.webmail_signature_defaults sd
                     JOIN ccm.signatures s ON s.signature_id = sd.signature_id
                    WHERE sd.mailbox_id = %s AND sd.user_id = %s AND (s.user_id IS NULL OR s.user_id = %s)""",
                (mailbox_id, c["user_id"], c["user_id"]))
    r = cur.fetchone()
    if r:
        return dict(r, source="mailbox")
    cur.execute("""SELECT signature_id, name, body_html FROM ccm.signatures WHERE is_default AND (user_id = %s OR user_id IS NULL)
                    ORDER BY user_id NULLS LAST LIMIT 1""", (c["user_id"],))
    r = cur.fetchone()
    return dict(r, source="default") if r else None


@router.get(P + "/mailboxes")
def mailboxes(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(MB_SQL + """ AND ((m.kind = 'personal' AND m.owner_user_id = %s)
                                    OR EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = m.mailbox_id
                                                                                     AND mm.user_id = %s AND mm.can_read))
                                 ORDER BY m.kind DESC, m.address""", (c["user_id"], c["user_id"]))
        rows = cur.fetchall()
        items = []
        for mb in rows:
            cur.execute("SELECT unseen, messages FROM ccm.webmail_state WHERE mailbox_id = %s AND folder = 'INBOX'", (mb["mailbox_id"],))
            st = cur.fetchone() or {}
            cur.execute("SELECT sync_state, last_error FROM ccm.webmail_sieve WHERE mailbox_id = %s", (mb["mailbox_id"],))
            sv = cur.fetchone()
            sig = _signature(cur, c, mb["mailbox_id"])
            items.append({"mailbox_id": mb["mailbox_id"], "address": mb["address"], "display_name": mb["display_name"],
                          "kind": mb["kind"], "ready": _ready(mb), "infrastructure_pending": mb["sync_state"] == "pending_infrastructure",
                          "status": mb["status"], "my_rights": _rights(cur, c, mb), "inbox_unseen": st.get("unseen"),
                          "default_signature_id": sig["signature_id"] if sig and sig["source"] == "mailbox" else None,
                          "filters_sync_state": sv["sync_state"] if sv else None})
    return {"items": items, "next_cursor": None, "infrastructure": "ready" if imapgw.available() else "mail_infrastructure_pending"}


@router.put(MBP + "/signature-default")
def signature_default(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "send", ready=False)
        sid = d.get("signature_id")
        if sid is None:
            cur.execute("DELETE FROM ccm.webmail_signature_defaults WHERE mailbox_id = %s AND user_id = %s", (mb["mailbox_id"], c["user_id"]))
        else:
            sid = _uuid(sid, "signature_id")
            cur.execute("SELECT 1 FROM ccm.signatures WHERE signature_id = %s AND (user_id IS NULL OR user_id = %s)", (sid, c["user_id"]))
            if not cur.fetchone():
                _invalid("signature_id", "unknown_signature")
            cur.execute("""INSERT INTO ccm.webmail_signature_defaults(org_id, mailbox_id, user_id, signature_id) VALUES (%s,%s,%s,%s)
                           ON CONFLICT (mailbox_id, user_id) DO UPDATE SET signature_id = EXCLUDED.signature_id, updated_at = now()""",
                        (c["org_id"], mb["mailbox_id"], c["user_id"], sid))
        return {"signature": _signature(cur, c, mb["mailbox_id"])}


# =====================================================================================================
# Ordner
# =====================================================================================================
def _folder_out(f: dict, st: dict | None, delimiter: str | None) -> dict:
    name = f["name"]
    parent = name.rsplit(delimiter, 1)[0] if delimiter and delimiter in name else None
    return {"folder_id": fid_of(name), "name": name, "display_name": name.rsplit(delimiter, 1)[-1] if delimiter else name,
            "parent_id": fid_of(parent) if parent else None, "special": f.get("special"), "delimiter": delimiter,
            "messages": (st or {}).get("messages"), "unseen": (st or {}).get("unseen"), "uidnext": (st or {}).get("uidnext"),
            "uidvalidity": (st or {}).get("uidvalidity"), "highestmodseq": (st or {}).get("highestmodseq")}


@router.get(MBP + "/folders")
def folders_list(req: Request, mailbox_id: uuid.UUID, counts: bool = True):
    c = ctx(req)
    _infra()
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        _watch(cur, c, mb["mailbox_id"])
    with _store(mb["address"]) as s:
        folders = s.list_folders()
        special = s.special_folders()
        roles = {v: k for k, v in special.items()}
        out, states = [], {}
        for f in folders[:300]:
            f = dict(f, special=roles.get(f["name"], f.get("special")))
            st = s.status(f["name"]) if counts else None
            if st:
                states[f["name"]] = st
            out.append(_folder_out(f, st, f.get("delimiter") or s.delimiter))
    if states:
        with db.tenant(c["org_id"]) as cur:
            cur.execute("SELECT ccm.webmail_state_update(%s, %s, %s, NULL)", (mb["mailbox_id"], json.dumps(states), len(folders) <= 300))
    rank = {k: i for i, k in enumerate(imapgw.SPECIAL)}
    out.sort(key=lambda x: (rank.get(x["special"], 99), x["name"].lower()))
    return {"items": out, "next_cursor": None, "delimiter": s.delimiter}


@router.post(MBP + "/folders", status_code=201)
def folders_create(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    _infra()
    d = body_json(raw)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _store(mb["address"]) as s:
        s.list_folders()
        delim = s.delimiter or "/"
        name = _folder_name(d.get("name"), "name", "")
        if delim in name:
            _invalid("name", "delimiter_not_allowed")
        full = name
        if d.get("parent_id"):
            parent = folder_of(d["parent_id"])
            if parent not in {f["name"] for f in s.list_folders()}:
                _invalid("parent_id", "unknown_folder")
            full = parent + delim + name
        if full in {f["name"] for f in s.list_folders()}:
            raise Fail(409, "folder_exists")
        s.create_folder(full)
        return _folder_out({"name": full, "special": None}, None, delim)


@router.patch(FP)
def folders_rename(req: Request, mailbox_id: uuid.UUID, folder_id: str, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    _infra()
    d = body_json(raw)
    old = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _store(mb["address"]) as s:
        folders = {f["name"] for f in s.list_folders()}
        if old not in folders:
            raise Fail(404, "folder_not_found")
        if old in s.special_folders().values():
            raise Fail(409, "special_folder")
        delim = s.delimiter or "/"
        name = _folder_name(d.get("name"), "name", "")
        if delim in name:
            _invalid("name", "delimiter_not_allowed")
        new = (old.rsplit(delim, 1)[0] + delim + name) if delim in old else name
        if new in folders:
            raise Fail(409, "folder_exists")
        s.rename_folder(old, new)
        return _folder_out({"name": new, "special": None}, None, delim)


@router.delete(FP, status_code=204)
def folders_delete(req: Request, mailbox_id: uuid.UUID, folder_id: str):
    c = ctx(req)
    _infra()
    name = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _store(mb["address"]) as s:
        if name not in {f["name"] for f in s.list_folders()}:
            raise Fail(404, "folder_not_found")
        if name in s.special_folders().values():
            raise Fail(409, "special_folder")
        st = s.status(name)
        if (st.get("messages") or 0) > 0:
            raise Fail(409, "folder_not_empty", {"messages": st.get("messages")})
        s.delete_folder(name)
    with db.tenant(c["org_id"]) as cur:
        audit(cur, c, "webmail.folder_deleted", "mailbox", str(mb["mailbox_id"]), None, req)
    return Response(status_code=204)


# =====================================================================================================
# Nachrichtenliste, Lesen, Anhänge, Rohdaten
# =====================================================================================================
def _flags_out(flags, kwmap: dict) -> dict:
    fl = {str(f).lower() for f in flags or ()}
    return {"seen": "\\seen" in fl, "flagged": "\\flagged" in fl, "answered": "\\answered" in fl, "draft": "\\draft" in fl,
            "forwarded": "$forwarded" in fl, "tags": sorted(kwmap[f] for f in fl if f in kwmap)}


def _thread_id(root: str | None, uid: int, fid: str) -> str:
    return hashlib.sha256(root.encode()).hexdigest()[:24] if root else f"u{uid}-{fid[:16]}"


def _item(fid: str, r: dict, kwmap: dict) -> dict:
    h = M.header_summary(r["header"])
    return {"uid": r["uid"], "folder_id": fid, **_flags_out(r["flags"], kwmap), "from": h["from"], "to": h["to"], "cc": h["cc"],
            "priority": h["priority"], "subject": h["subject"], "date": h["date"] or r.get("internaldate"), "internal_date": r.get("internaldate"),
            "size": r.get("size"), "has_attachments": h["has_attachments"], "message_id": h["message_id"],
            "thread_id": _thread_id(h["thread_root"], r["uid"], fid)}


def _ordered(rows: list[dict], order: list[int]) -> list[dict]:
    by = {r["uid"]: r for r in rows}
    return [by[u] for u in order if u in by]


def _page(uids: list[int], cursor: str | None, n: int, uidvalidity, sort: str) -> tuple[list[int], str | None]:
    start = 0
    if cursor:
        cv = _dec(cursor)
        if cv.get("v") != uidvalidity or cv.get("s") != sort:
            raise Fail(409, "cursor_expired")
        try:
            start = uids.index(int(cv.get("u"))) + 1
        except (ValueError, TypeError):
            start = min(max(int(cv.get("o") or 0), 0), len(uids))
    page = uids[start:start + n]
    nxt = _enc({"v": uidvalidity, "u": page[-1], "o": start + len(page), "s": sort}) if page and start + n < len(uids) else None
    return page, nxt


@router.get(FP + "/messages")
def messages_list(req: Request, mailbox_id: uuid.UUID, folder_id: str, limit: int = 50, cursor: str | None = None,
                  sort: str = "arrival", order: str = "desc", unread: bool | None = None, flagged: bool | None = None,
                  tag_id: str | None = None, threads: bool = False, q: str | None = None):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    if sort not in SORTS or order not in ("asc", "desc"):
        _invalid("sort")
    n = lim(limit)
    crit: dict = {}
    if unread is not None:
        crit["unread"] = unread
    if flagged is not None:
        crit["flagged"] = flagged
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        _watch(cur, c, mb["mailbox_id"])
        kwmap = _kwmap(cur)
        if tag_id:
            crit["keyword"] = [_tag_keyword(cur, tag_id)]
        if q:
            apply_q(cur, crit, q)
    tokens, utf8 = imapgw.build_search(crit)
    with _store(mb["address"]) as s:
        meta = s.folder_meta(folder)
        uids = None
        if sort != "arrival":
            uids = s.sort(folder, ("REVERSE " if order == "desc" else "") + SORTS[sort], tokens, utf8)
        if uids is None:
            uids = sorted(s.search(folder, tokens, utf8), reverse=(order == "desc"))
        page, nxt = _page(uids, cursor, n, meta["uidvalidity"],
                          hashlib.sha256(f"{sort}:{order}:{unread}:{flagged}:{tag_id}:{q}".encode()).hexdigest()[:16])
        rows = _ordered(s.fetch_headers(folder, page), page)
    items = [_item(folder_id, r, kwmap) for r in rows]
    if threads:
        seen: dict[str, dict] = {}
        out = []
        for it in items:
            if it["thread_id"] in seen:
                seen[it["thread_id"]]["thread_count"] += 1
                seen[it["thread_id"]]["thread_unseen"] += 0 if it["seen"] else 1
                continue
            it = dict(it, thread_count=1, thread_unseen=0 if it["seen"] else 1)
            seen[it["thread_id"]] = it
            out.append(it)
        items = out
    return {"items": items, "next_cursor": nxt, "total": len(uids), "uidvalidity": meta["uidvalidity"],
            "highestmodseq": meta.get("highestmodseq")}


def _load_msg(s, folder: str, uid: int) -> tuple[dict, bytes]:
    hdr = s.fetch_headers(folder, [uid])
    if not hdr:
        raise Fail(404, "not_found")
    raw = s.fetch_raw(folder, uid)
    if raw is None:
        raise Fail(404, "not_found")
    return hdr[0], raw


@router.get(FP + "/messages/{uid}")
def message_get(req: Request, mailbox_id: uuid.UUID, folder_id: str, uid: int, load_images: bool = False, mark_read: bool = True):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        kwmap = _kwmap(cur)
    with _store(mb["address"]) as s:
        h, raw = _load_msg(s, folder, uid)
        try:
            p = M.parse(raw, load_images=load_images)
        except ValueError:
            raise Fail(413, "message_too_large") from None
        if mark_read and "\\seen" not in {f.lower() for f in h["flags"]}:
            s.store_flags(folder, [uid], True, ["\\Seen"])
            h["flags"] = set(h["flags"]) | {"\\Seen"}
    root = p.pop("thread_root")
    return {**p, "uid": uid, "folder_id": folder_id, **_flags_out(h["flags"], kwmap), "size": h.get("size"),
            "internal_date": h.get("internaldate"), "thread_id": _thread_id(root, uid, folder_id),
            "images_loaded": bool(load_images)}


def _stream(data: bytes, chunk: int = 65536):
    for i in range(0, len(data), chunk):
        yield data[i:i + chunk]


@router.get(FP + "/messages/{uid}/attachments/{part_id}")
def attachment_download(req: Request, mailbox_id: uuid.UUID, folder_id: str, uid: int, part_id: int):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
    with _store(mb["address"]) as s:
        _, raw = _load_msg(s, folder, uid)
    a = M.attachment(raw, part_id)
    if not a:
        raise Fail(404, "not_found")
    fname, _ctype, data = a
    return StreamingResponse(_stream(data), media_type="application/octet-stream",
                             headers={"Content-Disposition": M.content_disposition(fname), "Content-Length": str(len(data)), **NOCACHE})


@router.get(FP + "/messages/{uid}/raw")
def message_raw(req: Request, mailbox_id: uuid.UUID, folder_id: str, uid: int):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
    with _store(mb["address"]) as s:
        _, raw = _load_msg(s, folder, uid)
    return StreamingResponse(_stream(raw), media_type="application/octet-stream",
                             headers={"Content-Disposition": M.content_disposition(f"message-{uid}.eml"),
                                      "Content-Length": str(len(raw)), **NOCACHE})


@router.get(FP + "/messages/{uid}/thread")
def message_thread(req: Request, mailbox_id: uuid.UUID, folder_id: str, uid: int):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        kwmap = _kwmap(cur)
    out: dict[tuple[str, int], dict] = {}
    with _store(mb["address"]) as s:
        hdr = s.fetch_headers(folder, [uid])
        if not hdr:
            raise Fail(404, "not_found")
        h = M.header_summary(hdr[0]["header"])
        root = h["thread_root"]
        folders = [folder]
        sp = s.special_folders()
        for role in ("inbox", "sent", "archive"):
            if sp.get(role) and sp[role] not in folders:
                folders.append(sp[role])
        if not root:
            out[(folder, uid)] = _item(folder_id, hdr[0], kwmap)
        else:
            ra = imapgw.imap_string(root)
            crit = [b"OR", b"HEADER", b'"Message-ID"', ra, b"HEADER", b'"References"', ra]
            for f in folders:
                try:
                    found = s.search(f, crit)[-100:]
                except GatewayError as e:
                    if e.code == "folder_not_found":
                        continue
                    raise
                for r in s.fetch_headers(f, found):
                    out[(f, r["uid"])] = _item(fid_of(f), r, kwmap)
            if (folder, uid) not in out:
                out[(folder, uid)] = _item(folder_id, hdr[0], kwmap)
    items = sorted(out.values(), key=lambda x: (x["date"] or datetime.min.replace(tzinfo=timezone.utc)))
    return {"items": items[-200:], "next_cursor": None, "thread_id": items[0]["thread_id"] if items else None}


# =====================================================================================================
# Aktionen: gelesen/ungelesen, Stern, Etiketten, verschieben, kopieren, löschen, archivieren, Spam, Snooze
# =====================================================================================================
ACTIONS = {"read", "unread", "flag", "unflag", "tag", "untag", "move", "copy", "delete", "archive", "spam", "not_spam", "snooze"}


@router.post(FP + "/actions")
def actions(req: Request, mailbox_id: uuid.UUID, folder_id: str, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    d = body_json(raw)
    act = d.get("action")
    if act not in ACTIONS:
        _invalid("action")
    uids = _uids(d.get("uids"), 50 if act == "snooze" else MAX_UIDS)
    until = None
    if act == "snooze":
        until = _ts(d.get("until"), "until")
        now = datetime.now(timezone.utc)
        if not now + timedelta(seconds=60) <= until <= now + timedelta(days=365):
            _invalid("until", "out_of_range")
    target = folder_of(d["target_folder_id"]) if act in ("move", "copy") and d.get("target_folder_id") else None
    if act in ("move", "copy") and not target:
        _invalid("target_folder_id", "required")
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        kw = _tag_keyword(cur, d.get("tag_id")) if act in ("tag", "untag") else None
    result: dict = {"action": act, "count": len(uids)}
    snoozed: list[dict] = []
    with _store(mb["address"]) as s:
        if folder not in {f["name"] for f in s.list_folders()}:
            raise Fail(404, "folder_not_found")
        if act in ("read", "unread"):
            s.store_flags(folder, uids, act == "read", ["\\Seen"])
        elif act in ("flag", "unflag"):
            s.store_flags(folder, uids, act == "flag", ["\\Flagged"])
        elif act in ("tag", "untag"):
            s.store_flags(folder, uids, act == "tag", [kw])
        elif act in ("move", "copy"):
            if target not in {f["name"] for f in s.list_folders()}:
                raise Fail(404, "folder_not_found")
            if target == folder:
                _invalid("target_folder_id", "same_folder")
            result["mapping"] = (s.move if act == "move" else s.copy)(folder, uids, target)
            result["target_folder_id"] = fid_of(target)
        elif act in ("archive", "spam", "not_spam"):
            dest = "INBOX" if act == "not_spam" else s.ensure_special("archive" if act == "archive" else "junk")
            if dest == folder:
                _invalid("action", "same_folder")
            result["mapping"] = s.move(folder, uids, dest)
            result["target_folder_id"] = fid_of(dest)
        elif act == "delete":
            trash = s.ensure_special("trash")
            if folder == trash or d.get("permanent") is True:
                if d.get("permanent") is not True:
                    raise Fail(409, "confirm_permanent", {"hint": "permanent=true"})
                s.expunge(folder, uids)
                result["permanent"] = True
            else:
                result["mapping"] = s.move(folder, uids, trash)
                result["target_folder_id"] = fid_of(trash)
        elif act == "snooze":
            dest = s.ensure_special("snoozed")
            if dest == folder:
                _invalid("action", "same_folder")
            heads = {r["uid"]: M.header_summary(r["header"]).get("message_id") for r in s.fetch_headers(folder, uids)}
            if not heads:
                raise Fail(404, "not_found")
            meta = s.folder_meta(dest)
            mapping = s.move(folder, sorted(heads), dest)
            snoozed = [{"uid": mapping.get(u), "message_id": heads[u], "uidvalidity": meta.get("uidvalidity")} for u in sorted(heads)]
            result["target_folder_id"] = fid_of(dest)
            result["mapping"] = mapping
    if result.get("mapping") is not None:
        result["mapping"] = {str(k): v for k, v in result["mapping"].items()}
    if act == "delete" and result.get("permanent") or snoozed:
        with db.tenant(c["org_id"]) as cur:
            if snoozed:
                ids = []
                for sn in snoozed:
                    cur.execute("""INSERT INTO ccm.webmail_snoozes(org_id, mailbox_id, user_id, message_id_hdr, snoozed_uid, uidvalidity, wake_at)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING snooze_id""",
                                (c["org_id"], mb["mailbox_id"], c["user_id"], sn["message_id"], sn["uid"], sn["uidvalidity"], until))
                    ids.append(cur.fetchone()["snooze_id"])
                result["snooze_ids"] = ids
                result["wake_at"] = until
            else:
                audit(cur, c, "webmail.messages_deleted", "mailbox", str(mb["mailbox_id"]), {"count": len(uids)}, req)
    return result


@router.get(MBP + "/snoozed")
def snoozed_list(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, ready=False)
        cur.execute("""SELECT snooze_id, wake_at, snoozed_uid, (user_id = %s) AS mine, created_at FROM ccm.webmail_snoozes
                        WHERE mailbox_id = %s AND state = 'waiting' ORDER BY wake_at LIMIT 500""", (c["user_id"], mb["mailbox_id"]))
        return {"items": cur.fetchall(), "next_cursor": None}


@router.delete(P + "/snoozes/{snooze_id}", status_code=204)
def snooze_wake_now(req: Request, snooze_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT mailbox_id FROM ccm.webmail_snoozes WHERE snooze_id = %s AND state = 'waiting'", (snooze_id,))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        _access(cur, c, r["mailbox_id"], ready=False)
        cur.execute("UPDATE ccm.webmail_snoozes SET wake_at = now() WHERE snooze_id = %s", (snooze_id,))
    return Response(status_code=204)


# =====================================================================================================
# Delta-Sync (CONDSTORE/QRESYNC) für die PWA
# =====================================================================================================
@router.get(FP + "/sync")
def folder_sync(req: Request, mailbox_id: uuid.UUID, folder_id: str, uidvalidity: int | None = None, modseq: int = 0):
    c = ctx(req)
    _infra()
    folder = folder_of(folder_id)
    if modseq < 0:
        _invalid("modseq")
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        kwmap = _kwmap(cur)
        _watch(cur, c, mb["mailbox_id"])
    with _store(mb["address"]) as s:
        ch = s.changes(folder, modseq)
    uids = ch.get("uids") or []
    base = {"folder_id": folder_id, "uidvalidity": ch.get("uidvalidity"), "highestmodseq": ch.get("highestmodseq"),
            "uids": imapgw.uid_set(uids).decode() if uids else "", "count": len(uids),
            "condstore": ch.get("changed") is not None}
    if uidvalidity is not None and uidvalidity != ch.get("uidvalidity"):
        return {**base, "reset": True, "changed": [], "vanished": None}
    changed = [{"uid": x["uid"], "modseq": x.get("modseq"), **_flags_out(x["flags"], kwmap)} for x in (ch.get("changed") or [])]
    van = ch.get("vanished")
    return {**base, "reset": False, "changed": changed[:5000], "changed_truncated": len(changed) > 5000,
            "vanished": imapgw.uid_set(van).decode() if van else ("" if van is not None else None)}


# =====================================================================================================
# Suche
# =====================================================================================================
def _search_input(cur, d: dict) -> dict:
    crit: dict = {}
    for f in imapgw.TEXT_FIELDS:
        v = _str(d, f, 200)
        if v:
            crit[f] = v
    for k in ("since", "before"):
        dv = _date(d.get(k), k)
        if dv:
            crit[k] = dv
    if crit.get("since") and crit.get("before") and crit["since"] >= crit["before"]:
        _invalid("before", "before_since")
    for k in ("flagged", "unread", "has_attachment", "answered"):
        v = _bool(d, k)
        if v is not None:
            crit[k] = v
    for k in ("larger", "smaller"):
        v = _int(d, k, 0, 2_000_000_000)
        if v is not None:
            crit[k] = v
    if d.get("tag_id"):
        crit["keyword"] = [_tag_keyword(cur, d["tag_id"])]
    if d.get("q") is not None:
        if not isinstance(d["q"], str):
            _invalid("q")
        apply_q(cur, crit, d["q"])
    return crit


def apply_q(cur, crit: dict, q: str):
    """Suchoperatoren (core/ccm/searchq.py) in IMAP-Kriterien übernehmen; mehrere Werte je Feld = UND."""
    try:
        pq = searchq.parse(q, strict=True)
    except searchq.QueryError as e:
        _invalid("q", e.reason)
    for k, vals in (("from", pq.from_), ("to", pq.to), ("subject", pq.subject), ("text", pq.text)):
        if vals:
            cur_v = crit.get(k)
            crit[k] = ([cur_v] if isinstance(cur_v, str) else list(cur_v or [])) + vals
    if pq.tags:
        cur.execute("SELECT lower(name) AS n, keyword FROM ccm.webmail_tags")
        by = {r["n"]: r["keyword"] for r in cur.fetchall()}
        for t in pq.tags:
            if t.lower() not in by:
                _invalid("q", "unknown_tag")
            crit.setdefault("keyword", []).append(by[t.lower()])
    if pq.after:
        crit["since"] = pq.after
    if pq.before:
        crit["before"] = pq.before
    if pq.has_attachment:
        crit["has_attachment"] = True
    if pq.starred is not None:
        crit["flagged"] = pq.starred
    if pq.unread is not None:
        crit["unread"] = pq.unread


@router.post(MBP + "/search")
def search(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    _infra()
    d = body_json(raw)
    LIMIT.check(f"wmsearch:{c['user_id']}", 60, 60)
    n = lim(d.get("limit") if isinstance(d.get("limit"), int) else 50)
    all_folders = _bool(d, "all_folders", False)
    include_trash = _bool(d, "include_trash_spam", False)
    folder = folder_of(d["folder_id"]) if d.get("folder_id") else None
    if not folder and not all_folders:
        folder = "INBOX"
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
        crit = _search_input(cur, d)
        kwmap = _kwmap(cur)
    tokens, utf8 = imapgw.build_search(crit)
    found: list[dict] = []
    truncated = False
    with _store(mb["address"]) as s:
        names = [f["name"] for f in s.list_folders()]
        if all_folders:
            sp = s.special_folders()
            skip = set() if include_trash else {sp.get("trash"), sp.get("junk")}
            skip.add(sp.get("snoozed"))
            targets = [x for x in names if x not in skip][:50]
            truncated = len(names) - len(skip & set(names)) > 50
        else:
            if folder not in names:
                raise Fail(404, "folder_not_found")
            targets = [folder]
        for f in targets:
            uids = sorted(s.search(f, tokens, utf8), reverse=True)
            if len(uids) > n:
                truncated = True
            for r in s.fetch_headers(f, uids[:n]):
                found.append(_item(fid_of(f), r, kwmap))
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    found.sort(key=lambda x: (x["date"] or x["internal_date"] or epoch), reverse=True)
    if len(found) > n:
        truncated = True
    return {"items": found[:n], "next_cursor": None, "truncated": truncated, "folders_searched": len(targets)}


# =====================================================================================================
# Verfassen: Vorbelegung, Entwürfe, Senden (mit Rückgängig/geplant), Postausgang
# =====================================================================================================
@router.get(FP + "/messages/{uid}/compose")
def compose_prefill(req: Request, mailbox_id: uuid.UUID, folder_id: str, uid: int, mode: str = "reply"):
    c = ctx(req)
    _infra()
    if mode not in ("reply", "reply_all", "forward", "draft"):
        _invalid("mode")
    folder = folder_of(folder_id)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "send")
        own = _own_addresses(cur, mb)
        sig = _signature(cur, c, mb["mailbox_id"])
    with _store(mb["address"]) as s:
        _, raw = _load_msg(s, folder, uid)
    p = M.parse(raw)
    f = M.reply_fields(p, mode, own)
    if mode == "draft":
        f["html"] = C.clean_html(f.get("html") or "")
    out = {"mode": mode, **f, "source": {"folder_id": folder_id, "uid": uid, "mode": mode},
           "signature": sig if mode != "draft" else None,
           "attachments": [a for a in p["attachments"] if not a["inline"]] if mode in ("forward", "draft") else []}
    return out


def _addrs(d: dict, key: str) -> list[dict]:
    return [{"email": a["email"].strip().lower(), "name": a.get("name")} for a in addr_list(d.get(key), key)]


def _compose_input(d: dict, for_draft: bool) -> dict:
    to, cc, bcc = _addrs(d, "to"), _addrs(d, "cc"), _addrs(d, "bcc")
    subject = d.get("subject") or ""
    if not isinstance(subject, str) or len(subject) > 250 or "\r" in subject or "\n" in subject:
        _invalid("subject")
    html_in = d.get("html") or ""
    if not isinstance(html_in, str) or len(html_in) > MAX_HTML:
        _invalid("html")
    body_html = C.clean_html(html_in)
    text = d.get("text")
    if text is not None and (not isinstance(text, str) or len(text) > MAX_HTML):
        _invalid("text")
    att = d.get("attachment_ids") or []
    if not isinstance(att, list) or len(att) > MAX_ATTACHMENTS:
        _invalid("attachment_ids")
    att = list(dict.fromkeys(_uuid(a, "attachment_ids") for a in att))
    src = d.get("source")
    if src is not None:
        if not isinstance(src, dict) or src.get("mode") not in ("reply", "reply_all", "forward", "draft"):
            _invalid("source")
        u = src.get("uid")
        if not isinstance(u, int) or isinstance(u, bool) or not 1 <= u <= 4294967295:
            _invalid("source")
        src = {"folder": folder_of(src.get("folder_id")), "folder_id": src.get("folder_id"), "uid": u, "mode": src["mode"]}
    opts = d.get("options") or {}
    if not isinstance(opts, dict):
        _invalid("options")
    priority = opts.get("priority", d.get("priority", "normal")) or "normal"
    if priority not in ("low", "normal", "high"):
        _invalid("options.priority")
    if not for_draft and not (to or cc or bcc):
        _invalid("to", "required")
    return {"priority": priority, "send_at": opts.get("send_at", d.get("send_at")),
            "to": to, "cc": cc, "bcc": bcc, "subject": subject.strip(), "html": body_html,
            "text": text if text is not None else C.html_to_text(body_html), "attachment_ids": att, "source": src,
            "forward_as_attachment": _bool(d, "forward_as_attachment", False),
            "include_original_attachments": _bool(d, "include_original_attachments", False)}


def _load_attachments(cur, ids: list[str], user_id) -> list[tuple[str, str, bytes]]:
    if not ids:
        return []
    cur.execute("""SELECT attachment_id, filename, content_type, size, scan_status, data FROM ccm.attachments
                    WHERE attachment_id = ANY (%s::uuid[]) AND direction = 'out' AND created_by = %s""", (ids, user_id))
    rows = {str(r["attachment_id"]): r for r in cur.fetchall()}
    if len(rows) != len(ids):
        _invalid("attachment_ids", "unknown_attachment")
    if any(r["scan_status"] == "pending" for r in rows.values()):
        raise Fail(409, "attachment_scan_pending")
    if any(r["scan_status"] != "clean" for r in rows.values()):
        raise Fail(409, "attachment_not_clean")
    return [(rows[i]["filename"], rows[i]["content_type"], bytes(rows[i]["data"])) for i in ids]


def _build(mb: dict, v: dict, atts: list, s, include_bcc: bool) -> tuple[bytes, str, dict | None]:
    """Mail bauen; Quelle (Antwort/Weiterleitung) live aus dem Mailserver. -> (mime, message_id, answered-Markierung)"""
    irt, refs, extra_atts, msgs, answered = None, [], [], [], None
    src = v["source"]
    if src:
        h, raw = _load_msg(s, src["folder"], src["uid"])
        p = M.parse(raw)
        if src["mode"] in ("reply", "reply_all"):
            irt, refs = M.thread_headers(p)
            answered = {"folder": src["folder"], "uid": src["uid"], "flag": "\\Answered"}
        elif src["mode"] == "forward":
            _, refs = M.thread_headers(p)
            answered = {"folder": src["folder"], "uid": src["uid"], "flag": "$Forwarded"}
            if v["forward_as_attachment"]:
                msgs.append((M.safe_filename(p.get("subject") or "message", "message")[:80] + ".eml", raw))
            elif v["include_original_attachments"]:
                for a in p["attachments"]:
                    if a["inline"]:
                        continue
                    got = M.attachment(raw, a["part_id"])
                    if got:
                        extra_atts.append(got)
        elif src["mode"] == "draft":
            irt, refs = p.get("in_reply_to"), p.get("references") or []
    mid = M.new_message_id(mb["domain"])
    mime = M.build(from_addr=mb["address"], from_name=mb["display_name"], to=v["to"], cc=v["cc"], bcc=v["bcc"],
                   subject=v["subject"], html_body=v["html"], text_body=v["text"], message_id=mid, in_reply_to=irt,
                   references=refs, attachments=list(atts) + extra_atts, attach_messages=msgs, include_bcc=include_bcc,
                   priority=v["priority"])
    if len(mime) > MAX_MESSAGE_BYTES:
        raise Fail(413, "message_too_large", {"limit": MAX_MESSAGE_BYTES})
    return mime, mid, answered


@router.post(MBP + "/drafts", status_code=201)
def drafts_save(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    _infra()
    d = body_json(raw, max_len=MAX_HTML * 2 + 100_000)
    v = _compose_input(d, for_draft=True)
    replace = d.get("replace_uid")
    if replace is not None and (not isinstance(replace, int) or isinstance(replace, bool) or replace < 1):
        _invalid("replace_uid")
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "send")
        atts = _load_attachments(cur, v["attachment_ids"], c["user_id"])
    LIMIT.check(f"wmdraft:{c['user_id']}", 120, 60)
    with _store(mb["address"]) as s:
        mime, mid, _ = _build(mb, v, atts, s, include_bcc=True)
        drafts = s.ensure_special("drafts")
        new_uid = s.append(drafts, mime, ["\\Draft", "\\Seen"])
        if replace:
            old = s.fetch_headers(drafts, [replace])
            if old and "\\draft" in {f.lower() for f in old[0]["flags"]}:
                s.expunge(drafts, [replace])
    return {"folder_id": fid_of(drafts), "uid": new_uid, "message_id": mid}


def _outbox_out(r: dict) -> dict:
    keys = ("outbox_id", "mailbox_id", "state", "scheduled", "not_before", "rcpt_count", "external_count", "size_bytes",
            "last_error", "created_at", "sent_at", "cancelled_at", "message_id_hdr")
    o = {k: r.get(k) for k in keys}
    o["undo_until"] = r["not_before"] if r.get("state") == "queued" and not r.get("scheduled") else None
    return o


def _payload_fields(r: dict) -> dict:
    """Entschlüsselten Postausgang zurück in Felder für den Editor (nur für den eigenen, noch nicht gesendeten Eintrag)."""
    p = json.loads(unseal(bytes(r["payload"]), str(r["outbox_id"])))
    parsed = M.parse(base64.b64decode(p["mime"]))
    vis = {a["email"] for a in parsed["to"] + parsed["cc"]}
    return {"to": parsed["to"], "cc": parsed["cc"], "bcc": [{"email": e, "name": None} for e in p["rcpts"] if e not in vis],
            "subject": parsed["subject"], "html": C.clean_html(parsed["html"] or ""), "text": parsed["text"],
            "in_reply_to": parsed["in_reply_to"], "references": parsed["references"],
            "attachments": [{k: a[k] for k in ("filename", "content_type", "size")} for a in parsed["attachments"]]}


OB_COLS = ("outbox_id, mailbox_id, user_id, state, scheduled, not_before, rcpt_count, external_count, size_bytes, last_error, "
           "created_at, sent_at, cancelled_at, message_id_hdr")


@router.post(MBP + "/send", status_code=202)
def send(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body),
         idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    c = ctx(req)
    _infra()
    need(c, "webmail.send")
    d = body_json(raw, max_len=MAX_HTML * 2 + 100_000)
    if idempotency_key is not None and not (8 <= len(idempotency_key) <= 100 and re.match(r"^[A-Za-z0-9_.:-]+$", idempotency_key)):
        _invalid("Idempotency-Key")
    v = _compose_input(d, for_draft=False)
    send_at = _ts(v["send_at"], "options.send_at") if v["send_at"] else None
    now = datetime.now(timezone.utc)
    if send_at and not now + timedelta(seconds=60) <= send_at <= now + timedelta(days=MAX_SCHEDULE_DAYS):
        _invalid("options.send_at", "out_of_range")
    undo = _int(d, "undo_seconds", 5, 30)
    draft_uid = d.get("draft_uid")
    if draft_uid is not None and (not isinstance(draft_uid, int) or isinstance(draft_uid, bool) or draft_uid < 1):
        _invalid("draft_uid")
    LIMIT.check(f"wmsend:{c['user_id']}", 30, 60)
    rcpts = list(dict.fromkeys(a["email"] for a in v["to"] + v["cc"] + v["bcc"]))
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "send")
        st = _settings(cur, c["org_id"])
        if idempotency_key:
            cur.execute(f"SELECT {OB_COLS} FROM ccm.webmail_outbox WHERE mailbox_id = %s AND user_id = %s AND idempotency_key = %s",
                        (mb["mailbox_id"], c["user_id"], idempotency_key))
            ex = cur.fetchone()
            if ex:
                return dict(_outbox_out(ex), duplicate=True)
        own = _own_domains(cur)
        ext = [a for a in rcpts if a.split("@", 1)[1] not in own]
        if len(rcpts) > st["max_recipients"]:
            raise Fail(422, "too_many_recipients", {"limit": st["max_recipients"], "count": len(rcpts)})
        if len(ext) > st["max_external_recipients"]:
            raise Fail(422, "too_many_external_recipients", {"limit": st["max_external_recipients"], "count": len(ext)})
        atts = _load_attachments(cur, v["attachment_ids"], c["user_id"])
    with _store(mb["address"]) as s:
        mime, mid, answered = _build(mb, v, atts, s, include_bcc=False)
    oid = str(uuid.uuid4())
    payload = seal(json.dumps({"rcpts": rcpts, "mime": base64.b64encode(mime).decode(), "answered": answered,
                               "bcc": [a["email"] for a in v["bcc"]]}), oid)
    try:
        with db.tenant(c["org_id"]) as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ccm.webmail_rate:{mb['mailbox_id']}",))
            cur.execute("""SELECT count(*) FILTER (WHERE created_at > now() - interval '1 hour') AS h, count(*) AS d
                             FROM ccm.webmail_outbox WHERE mailbox_id = %s AND created_at > now() - interval '1 day'
                              AND state <> 'cancelled'""", (mb["mailbox_id"],))
            cnt = cur.fetchone()
            if cnt["h"] >= st["mailbox_hourly_limit"]:
                raise Fail(429, "limit_reached", {"kind": "mailbox_hourly", "limit": st["mailbox_hourly_limit"]})
            if cnt["d"] >= st["mailbox_daily_limit"]:
                raise Fail(429, "limit_reached", {"kind": "mailbox_daily", "limit": st["mailbox_daily_limit"]})
            if send_at:
                nb_sql, nb_val = "%s", send_at
            else:
                nb_sql, nb_val = "now() + make_interval(secs => %s)", undo or st["undo_seconds"]
            cur.execute(f"""INSERT INTO ccm.webmail_outbox(outbox_id, org_id, mailbox_id, user_id, scheduled, not_before, payload,
                                                           rcpt_count, external_count, size_bytes, message_id_hdr, draft_uid, idempotency_key)
                            VALUES (%s,%s,%s,%s,%s,{nb_sql},%s,%s,%s,%s,%s,%s,%s) RETURNING {OB_COLS}""",
                        (oid, c["org_id"], mb["mailbox_id"], c["user_id"], send_at is not None, nb_val, payload, len(rcpts),
                         len(ext), len(mime), mid, draft_uid, idempotency_key))
            r = cur.fetchone()
            audit(cur, c, "webmail.send_queued", "webmail_outbox", oid,
                  {"recipients": len(rcpts), "external": len(ext), "scheduled": send_at is not None,
                   "attachments": len(atts), "mode": v["source"]["mode"] if v["source"] else "new"}, req)
    except Fail as e:
        if e.code != "conflict" or not idempotency_key:
            raise
        with db.tenant(c["org_id"]) as cur:
            cur.execute(f"SELECT {OB_COLS} FROM ccm.webmail_outbox WHERE mailbox_id = %s AND user_id = %s AND idempotency_key = %s",
                        (mb["mailbox_id"], c["user_id"], idempotency_key))
            return dict(_outbox_out(cur.fetchone()), duplicate=True)
    return _outbox_out(r)


@router.get(P + "/outbox")
def outbox_list(req: Request, state: str = "pending", limit: int = 50):
    c = ctx(req)
    need(c, "webmail.use")
    if state not in ("pending", "all"):
        _invalid("state")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT {OB_COLS}, payload FROM ccm.webmail_outbox WHERE user_id = %s
                         {"AND state IN ('queued','sending')" if state == 'pending' else ''}
                        ORDER BY created_at DESC LIMIT %s""", (c["user_id"], lim(limit)))
        rows = cur.fetchall()
    items = []
    for r in rows:
        o = _outbox_out(r)
        if r["state"] == "queued" and r["payload"] is not None:
            try:
                f = _payload_fields(r)
                o["subject"], o["to"] = f["subject"], f["to"]
            except Exception:  # noqa: BLE001
                o["subject"], o["to"] = None, None
        items.append(o)
    return {"items": items, "next_cursor": None}


@router.post(P + "/outbox/{outbox_id}/recall")
@router.post(P + "/outbox/{outbox_id}/cancel")
def outbox_cancel(req: Request, outbox_id: uuid.UUID):
    c = ctx(req)
    need(c, "webmail.send")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {OB_COLS}, payload FROM ccm.webmail_outbox WHERE outbox_id = %s AND user_id = %s FOR UPDATE",
                    (outbox_id, c["user_id"]))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        if r["state"] == "cancelled":
            raise Fail(409, "already_cancelled", {"state": r["state"]})
        if r["state"] != "queued":           # Versand hat begonnen (oder ist beendet): Rückruf nicht mehr möglich
            raise Fail(409, "too_late", {"state": r["state"]})
        fields = _payload_fields(r)
        cur.execute("""UPDATE ccm.webmail_outbox SET state = 'cancelled', payload = NULL, cancelled_at = now(), finished_at = now()
                        WHERE outbox_id = %s AND state = 'queued'""", (outbox_id,))
        audit(cur, c, "webmail.send_cancelled", "webmail_outbox", str(outbox_id), {"scheduled": r["scheduled"]}, req)
    return {"outbox_id": outbox_id, "state": "cancelled", "mailbox_id": r["mailbox_id"], "draft": fields}


# =====================================================================================================
# Filter (Sieve): Regeln, Abwesenheit, Weiterleitung, Absenderlisten
# =====================================================================================================
SIEVE_DEFAULT = {"rules": [], "vacation": {"enabled": False}, "forwarding": {"enabled": False, "target": None, "keep_copy": True,
                                                                                "target_status": None},
                 "senders": {"block": [], "allow": []}}
SIEVE_COLS = {"rules": "rules", "vacation": "vacation", "forwarding": "forwarding", "senders": "senders"}
R_FIELDS = {"from", "to", "cc", "recipient", "subject", "header", "body"}
R_OPS = {"contains", "not_contains", "is", "not_is"}
R_ACTIONS = {"move", "flag", "tag", "forward", "discard", "mark_read", "stop"}


def _sieve_row(cur, mailbox_id) -> dict:
    cur.execute("""SELECT rules, vacation, forwarding, senders, version, synced_version, sync_state, last_error, synced_at, updated_at
                     FROM ccm.webmail_sieve WHERE mailbox_id = %s""", (mailbox_id,))
    r = cur.fetchone()
    return dict(r) if r else {**SIEVE_DEFAULT, "version": 0, "synced_version": None, "sync_state": None, "last_error": None,
                              "synced_at": None, "updated_at": None}


def _sync_out(r: dict) -> dict:
    return {k: r.get(k) for k in ("version", "synced_version", "sync_state", "last_error", "synced_at", "updated_at")}


def _sieve_save(cur, c: dict, mb: dict, key: str, value):
    col = SIEVE_COLS[key]
    pend = "pending" if S.available() else "pending_infrastructure"
    cur.execute(f"""INSERT INTO ccm.webmail_sieve(mailbox_id, org_id, {col}, sync_state, updated_by) VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (mailbox_id) DO UPDATE SET {col} = EXCLUDED.{col}, version = ccm.webmail_sieve.version + 1,
                           sync_state = EXCLUDED.sync_state, next_attempt_at = now(), updated_by = EXCLUDED.updated_by,
                           updated_at = now()""", (mb["mailbox_id"], c["org_id"], json.dumps(value), pend, c["user_id"]))


def _external_targets(cur, org: str, addrs: list[str]) -> list[str]:
    own = _own_domains(cur)
    return [a for a in addrs if a.split("@", 1)[1] not in own]


def _gate_external(cur, org: str, addrs: list[str]) -> int:
    ext = _external_targets(cur, org, addrs)
    if ext:
        cur.execute("SELECT external_forwarding FROM ccm.mail_settings WHERE org_id = %s", (org,))
        s = cur.fetchone()
        if not (s and s["external_forwarding"]):
            raise Fail(403, "external_forwarding_disabled", {"count": len(ext)})
    return len(ext)


def _email(v, field: str) -> str:
    if not isinstance(v, str) or len(v) > 254 or not _EMAIL.match(v.strip().lower()):
        _invalid(field)
    return v.strip().lower()


def _rules_input(cur, org: str, v) -> tuple[list[dict], list[str]]:
    if not isinstance(v, list) or len(v) > 100:
        _invalid("rules")
    out, fwd = [], []
    cur.execute("SELECT tag_id FROM ccm.webmail_tags")
    tags = {str(r["tag_id"]) for r in cur.fetchall()}
    for i, r in enumerate(v):
        f = f"rules[{i}]"
        if not isinstance(r, dict):
            _invalid(f)
        name = _str(r, "name", 80, required=True)
        enabled = r.get("enabled", True)
        match = r.get("match", "all")
        if not isinstance(enabled, bool) or match not in ("all", "any"):
            _invalid(f)
        conds, acts = r.get("conditions"), r.get("actions")
        if not isinstance(conds, list) or not 1 <= len(conds) <= 10 or not isinstance(acts, list) or not 1 <= len(acts) <= 5:
            _invalid(f)
        cl = []
        for cd in conds:
            if not isinstance(cd, dict) or cd.get("field") not in R_FIELDS or cd.get("op") not in R_OPS:
                _invalid(f + ".conditions")
            val = cd.get("value")
            if not isinstance(val, str) or not 1 <= len(val.strip()) <= 200 or _CTRL.search(val):
                _invalid(f + ".conditions")
            x = {"field": cd["field"], "op": cd["op"], "value": val.strip()}
            if cd["field"] == "header":
                if not isinstance(cd.get("header"), str) or not _HDR.match(cd["header"]):
                    _invalid(f + ".conditions")
                x["header"] = cd["header"]
            cl.append(x)
        al = []
        for a in acts:
            if not isinstance(a, dict) or a.get("type") not in R_ACTIONS:
                _invalid(f + ".actions")
            t = a["type"]
            x = {"type": t}
            if t == "move":
                x["folder"] = _folder_name(a.get("folder"), f + ".actions", "")
            elif t == "tag":
                tid = _uuid(a.get("tag_id"), f + ".actions")
                if tid not in tags:
                    _invalid(f + ".actions", "unknown_tag")
                x["tag_id"] = tid
            elif t == "forward":
                x["to"] = _email(a.get("to"), f + ".actions")
                if x["to"].split("@", 1)[1] not in _own_domains(cur):
                    # externe Ziele nur über die bestätigte Weiterleitung (Bestätigungsmail), nie über Regeln
                    _invalid(f + ".actions", "external_target_requires_confirmation")
                keep = a.get("keep", True)
                if not isinstance(keep, bool):
                    _invalid(f + ".actions")
                x["keep"] = keep
                fwd.append(x["to"])
            al.append(x)
        rid = r.get("id")
        try:
            rid = str(uuid.UUID(str(rid))) if rid else str(uuid.uuid4())
        except ValueError:
            rid = str(uuid.uuid4())
        out.append({"id": rid, "name": name, "enabled": enabled, "match": match, "conditions": cl, "actions": al})
    return out, fwd


def _sieve_get(req: Request, mailbox_id, key: str) -> dict:
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, ready=False)
        r = _sieve_row(cur, mb["mailbox_id"])
        out = {key: r[key], "sync": _sync_out(r)}
        if key == "forwarding":
            out["mailbox_forward_active"] = bool(mb["forward_to"])
        return out


@router.get(MBP + "/filters")
def filters_get(req: Request, mailbox_id: uuid.UUID):
    return _sieve_get(req, mailbox_id, "rules")


@router.put(MBP + "/filters")
def filters_put(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage", ready=False)
        rules, fwd = _rules_input(cur, c["org_id"], d.get("rules"))
        ext = _gate_external(cur, c["org_id"], fwd)
        _sieve_save(cur, c, mb, "rules", rules)
        audit(cur, c, "webmail.filters_updated", "mailbox", str(mb["mailbox_id"]), {"rules": len(rules), "external_forwards": ext}, req)
        r = _sieve_row(cur, mb["mailbox_id"])
        return {"rules": r["rules"], "sync": _sync_out(r)}


VACATION_TEMPLATES = [
    {"locale": "en", "subject": "Out of office",
     "message": "Thank you for your message. I am currently out of the office and will reply after my return on {end_date}. "
                "For urgent matters please contact {contact}."},
    {"locale": "de", "subject": "Abwesenheitsnotiz",
     "message": "Vielen Dank für Ihre Nachricht. Ich bin derzeit nicht im Büro und antworte nach meiner Rückkehr am {end_date}. "
                "In dringenden Fällen wenden Sie sich bitte an {contact}."},
    {"locale": "vi", "subject": "Thông báo vắng mặt",
     "message": "Cảm ơn bạn đã gửi thư. Hiện tôi đang vắng mặt và sẽ trả lời sau khi trở lại vào ngày {end_date}. "
                "Nếu có việc gấp, vui lòng liên hệ {contact}."},
]


@router.get(P + "/vacation/templates")
def vacation_templates(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    return {"items": VACATION_TEMPLATES, "next_cursor": None, "placeholders": ["{end_date}", "{contact}"]}


@router.get(MBP + "/vacation")
def vacation_get(req: Request, mailbox_id: uuid.UUID):
    return _sieve_get(req, mailbox_id, "vacation")


@router.put(MBP + "/vacation")
def vacation_put(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Felder wie in der Lovable-Oberfläche: enabled, starts, ends, subject, message, internal_only (+ days)."""
    c = ctx(req)
    d = body_json(raw)
    enabled = _bool(d, "enabled")
    if enabled is None:
        _invalid("enabled", "required")
    subject = _str(d, "subject", 200, required=enabled)
    message = _str(d, "message", 4000, required=enabled, multiline=True)
    starts, ends = _date(d.get("starts"), "starts"), _date(d.get("ends"), "ends")
    if starts and ends and ends < starts:
        _invalid("ends", "before_starts")
    if enabled and ends and ends < datetime.now(timezone.utc).date() - timedelta(days=1):
        _invalid("ends", "in_past")
    days = _int(d, "days", 1, 30, 7)
    internal_only = _bool(d, "internal_only", False)
    v = {"enabled": enabled, "starts": starts.isoformat() if starts else None, "ends": ends.isoformat() if ends else None,
         "subject": subject or "", "message": message or "", "internal_only": internal_only, "days": days}
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage", ready=False)
        _sieve_save(cur, c, mb, "vacation", v)
        audit(cur, c, "webmail.vacation_updated", "mailbox", str(mb["mailbox_id"]), {"enabled": enabled}, req)
        r = _sieve_row(cur, mb["mailbox_id"])
        return {"vacation": r["vacation"], "sync": _sync_out(r)}


@router.get(MBP + "/forwarding")
def forwarding_get(req: Request, mailbox_id: uuid.UUID):
    return _sieve_get(req, mailbox_id, "forwarding")


@router.put(MBP + "/forwarding")
def forwarding_put(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """{enabled, target, keep_copy}. Ein externes Ziel muss per Bestätigungsmail bestätigt werden; solange es den Versand
    dieser Bestätigung noch nicht gibt, bleibt es target_status = pending_confirmation und wird NICHT in Sieve übernommen.
    Ziele auf Domains der eigenen Organisation gelten als bestätigt (confirmed)."""
    c = ctx(req)
    d = body_json(raw)
    enabled = _bool(d, "enabled")
    if enabled is None:
        _invalid("enabled", "required")
    target = _email(d["target"], "target") if d.get("target") else None
    if enabled and not target:
        _invalid("target", "required")
    keep = _bool(d, "keep_copy", True)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage", ready=False)
        if target and target in _own_addresses(cur, mb):
            _invalid("target", "self")
        ext = _gate_external(cur, c["org_id"], [target]) if (enabled and target) else 0
        old = _sieve_row(cur, mb["mailbox_id"])["forwarding"] or {}
        if not target:
            status = None
        elif not ext:
            status = "confirmed"
        elif old.get("target") == target and old.get("target_status") == "confirmed":
            status = "confirmed"
        else:
            status = "pending_confirmation"
        v = {"enabled": enabled, "target": target, "keep_copy": keep, "target_status": status}
        _sieve_save(cur, c, mb, "forwarding", v)
        audit(cur, c, "webmail.forwarding_updated", "mailbox", str(mb["mailbox_id"]),
              {"enabled": enabled, "external": bool(ext), "keep_copy": keep, "target_status": status}, req)
        r = _sieve_row(cur, mb["mailbox_id"])
        return {"forwarding": r["forwarding"], "sync": _sync_out(r), "mailbox_forward_active": bool(mb["forward_to"]),
                "effective": bool(enabled and status == "confirmed")}


def _sender_list(v, field: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 500:
        _invalid(field)
    out = []
    for a in v:
        if not isinstance(a, str) or len(a) > 254:
            _invalid(field)
        e = a.strip().lower()
        if e.startswith("@"):
            if not _DOMAIN.match(e[1:]):
                _invalid(field)
        elif not _EMAIL.match(e):
            _invalid(field)
        if e not in out:
            out.append(e)
    return out


@router.get(MBP + "/senders")
def senders_get(req: Request, mailbox_id: uuid.UUID):
    return _sieve_get(req, mailbox_id, "senders")


@router.put(MBP + "/senders")
def senders_put(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    block, allow = _sender_list(d.get("block"), "block"), _sender_list(d.get("allow"), "allow")
    if set(block) & set(allow):
        _invalid("allow", "also_blocked")
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage", ready=False)
        _sieve_save(cur, c, mb, "senders", {"block": block, "allow": allow})
        audit(cur, c, "webmail.senders_updated", "mailbox", str(mb["mailbox_id"]), {"block": len(block), "allow": len(allow)}, req)
        r = _sieve_row(cur, mb["mailbox_id"])
        return {"senders": r["senders"], "sync": _sync_out(r)}


def sieve_source(cur, org: str, mb: dict, r: dict) -> dict:
    """Gleiche Eingaben wie ccm.webmail_sieve_claim (Worker) – für die Vorschau in der API."""
    cur.execute("SELECT external_forwarding FROM ccm.mail_settings WHERE org_id = %s", (org,))
    s = cur.fetchone()
    cur.execute("SELECT domain FROM ccm.mail_domains WHERE deleted_at IS NULL AND purpose = 'business' ORDER BY domain")
    doms = [x["domain"] for x in cur.fetchall()]
    cur.execute("SELECT tag_id, keyword FROM ccm.webmail_tags")
    tags = {str(x["tag_id"]): x["keyword"] for x in cur.fetchall()}
    cur.execute("SELECT timezone FROM ccm.orgs WHERE org_id = %s", (org,))
    tz = (cur.fetchone() or {}).get("timezone")
    return {"rules": r["rules"], "vacation": r["vacation"], "forwarding": r["forwarding"], "senders": r["senders"],
            "version": r["version"], "tags": tags, "external_forwarding": bool(s and s["external_forwarding"]),
            "org_domains": doms, "own_addresses": sorted(_own_addresses(cur, mb)), "timezone": tz}


@router.get(MBP + "/sieve")
def sieve_preview(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage", ready=False)
        r = _sieve_row(cur, mb["mailbox_id"])
        src = sieve_source(cur, c["org_id"], mb, r)
    return {"script": S.compile_script(src), "script_name": S.SCRIPT_NAME, "sync": _sync_out(r)}


# =====================================================================================================
# Quarantäne und Spam-Schwellen (Mailcow-API)
# =====================================================================================================
@contextmanager
def _mc():
    if not mailcow.configured():
        raise Fail(503, "mail_infrastructure_pending")
    try:
        client = WebmailMailcow.from_env()
    except MailcowError:
        raise Fail(503, "mail_infrastructure_pending") from None
    try:
        yield client
    except MailcowError as e:
        if e.code == "not_found":
            raise Fail(404, "not_found") from None
        raise Fail(502, "mailcow_error", {"code": e.code}) from None
    finally:
        client.close()


@router.get(MBP + "/quarantine")
def quarantine_list(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
    with _mc() as mc:
        return {"items": mc.quarantine(mb["address"]), "next_cursor": None}


@router.post(MBP + "/quarantine/{qid}/release")
def quarantine_release(req: Request, mailbox_id: uuid.UUID, qid: int):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _mc() as mc:
        mc.quarantine_release(mb["address"], qid)
    with db.tenant(c["org_id"]) as cur:
        audit(cur, c, "webmail.quarantine_released", "mailbox", str(mb["mailbox_id"]), {"qid": qid}, req)
    return {"ok": True}


@router.delete(MBP + "/quarantine/{qid}", status_code=204)
def quarantine_delete(req: Request, mailbox_id: uuid.UUID, qid: int):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _mc() as mc:
        mc.quarantine_delete(mb["address"], qid)
    with db.tenant(c["org_id"]) as cur:
        audit(cur, c, "webmail.quarantine_deleted", "mailbox", str(mb["mailbox_id"]), {"qid": qid}, req)
    return Response(status_code=204)


@router.get(MBP + "/spam-settings")
def spam_get(req: Request, mailbox_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id)
    with _mc() as mc:
        return mc.spam_score(mb["address"])


@router.put(MBP + "/spam-settings")
def spam_put(req: Request, mailbox_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    lo, hi = d.get("low"), d.get("high")
    for k, v in (("low", lo), ("high", hi)):
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 1 <= v <= 50:
            _invalid(k)
    if lo >= hi:
        _invalid("high", "not_above_low")
    with db.tenant(c["org_id"]) as cur:
        mb = _access(cur, c, mailbox_id, "manage")
    with _mc() as mc:
        mc.set_spam_score(mb["address"], float(lo), float(hi))
        out = mc.spam_score(mb["address"])
    with db.tenant(c["org_id"]) as cur:
        audit(cur, c, "webmail.spam_settings", "mailbox", str(mb["mailbox_id"]), {"low": lo, "high": hi}, req)
    return out


# =====================================================================================================
# Änderungen (Benachrichtigungen per Abfrage) und Web-Push-Abos
# =====================================================================================================
@router.get(P + "/changes")
def changes(req: Request, since: int = 0, mailbox_id: uuid.UUID | None = None):
    c = ctx(req)
    need(c, "webmail.use")
    if since < 0:
        _invalid("since")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(MB_SQL + """ AND m.status = 'active' AND ((m.kind = 'personal' AND m.owner_user_id = %s)
                                    OR EXISTS (SELECT 1 FROM ccm.mailbox_members mm WHERE mm.mailbox_id = m.mailbox_id
                                                                                     AND mm.user_id = %s AND mm.can_read))""",
                    (c["user_id"], c["user_id"]))
        ids = [r["mailbox_id"] for r in cur.fetchall() if _ready(r)]
        if mailbox_id is not None:
            if mailbox_id not in ids:
                raise Fail(404, "not_found")
            ids = [mailbox_id]
        for i in ids:
            _watch(cur, c, i)
        cur.execute("""SELECT mailbox_id, folder, uidvalidity, uidnext, highestmodseq, messages, unseen, change_seq, changed_at
                         FROM ccm.webmail_state WHERE mailbox_id = ANY (%s::uuid[]) AND change_seq > %s
                        ORDER BY change_seq LIMIT 500""", ([str(i) for i in ids], since))
        rows = cur.fetchall()
    out = [{**{k: r[k] for k in ("mailbox_id", "folder", "uidvalidity", "uidnext", "messages", "unseen", "changed_at")},
            "folder_id": fid_of(r["folder"]), "highestmodseq": int(r["highestmodseq"]) if r["highestmodseq"] is not None else None}
           for r in rows]
    return {"cursor": max([r["change_seq"] for r in rows], default=since), "changes": out, "more": len(rows) == 500,
            "poll_after_seconds": 30}


@router.get(P + "/push/config")
def push_config(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    import os
    key = (os.environ.get("CCM_VAPID_PUBLIC_KEY") or "").strip()
    return {"enabled": bool(key), "vapid_public_key": key or None, "sending": bool(key) and os.environ.get("CCM_PUSH_SENDING") == "1"}


@router.get(P + "/push/subscriptions")
def push_list(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("""SELECT subscription_id, endpoint, created_at, last_used_at FROM ccm.webmail_push_subscriptions
                        WHERE user_id = %s ORDER BY created_at""", (c["user_id"],))
        rows = cur.fetchall()
    for r in rows:
        r["endpoint_host"] = urlsplit(r.pop("endpoint")).hostname
    return {"items": rows, "next_cursor": None}


@router.post(P + "/push/subscriptions", status_code=201)
def push_subscribe(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "webmail.use")
    d = body_json(raw, max_len=5000)
    ep = d.get("endpoint")
    keys = d.get("keys") or {}
    if not isinstance(ep, str) or not 12 <= len(ep) <= 1000 or _CTRL.search(ep) or " " in ep:
        _invalid("endpoint")
    u = urlsplit(ep)
    if u.scheme != "https" or not u.hostname or not _PUSH_HOSTS.match(u.hostname.lower()) or u.port not in (None, 443) or u.username:
        _invalid("endpoint", "push_service_not_allowed")
    if not isinstance(keys, dict) or not isinstance(keys.get("p256dh"), str) or not isinstance(keys.get("auth"), str) \
            or not re.match(r"^[A-Za-z0-9_-]{40,200}={0,2}$", keys["p256dh"]) or not re.match(r"^[A-Za-z0-9_-]{8,64}={0,2}$", keys["auth"]):
        _invalid("keys")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.webmail_push_subscriptions WHERE user_id = %s", (c["user_id"],))
        if cur.fetchone()["n"] >= 10:
            raise Fail(429, "limit_reached", {"kind": "push_subscriptions", "limit": 10})
        cur.execute("""INSERT INTO ccm.webmail_push_subscriptions(org_id, user_id, endpoint, p256dh, auth) VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (user_id, endpoint) DO UPDATE SET p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth
                       RETURNING subscription_id, created_at""", (c["org_id"], c["user_id"], ep, keys["p256dh"], keys["auth"]))
        return cur.fetchone()


@router.delete(P + "/push/subscriptions/{subscription_id}", status_code=204)
def push_unsubscribe(req: Request, subscription_id: uuid.UUID):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.webmail_push_subscriptions WHERE subscription_id = %s AND user_id = %s RETURNING 1",
                    (subscription_id, c["user_id"]))
        if not cur.fetchone():
            raise Fail(404, "not_found")
    return Response(status_code=204)


# =====================================================================================================
# Versandrichtlinie (Lovable: sending policy) und Benachrichtigungseinstellungen je Benutzer
# =====================================================================================================
@router.get(P + "/sending-policy")
def sending_policy_get(req: Request):
    """Sicht der Oberfläche auf die Versandregeln der Organisation (gleiche Daten wie /settings)."""
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        st = _settings(cur, c["org_id"])
    return {**st, "undo_min_seconds": 5, "undo_max_seconds": 30, "max_schedule_days": MAX_SCHEDULE_DAYS}


@router.put(P + "/sending-policy")
def sending_policy_put(req: Request, raw: bytes = Depends(raw_body)):
    settings_patch(req, raw)
    return sending_policy_get(req)


NOTIFY_DEFAULT = {"new_mail": True, "mentions": True, "assignments": True, "campaign_done": True, "digest": "off"}


def _notify_get(cur, c: dict) -> dict:
    cur.execute("""SELECT new_mail, mentions, assignments, campaign_done, digest, updated_at FROM ccm.webmail_notification_settings
                    WHERE user_id = %s""", (c["user_id"],))
    return cur.fetchone() or {**NOTIFY_DEFAULT, "updated_at": None}


@router.get(P + "/notification-settings")
def notify_get(req: Request):
    c = ctx(req)
    need(c, "webmail.use")
    with db.tenant(c["org_id"]) as cur:
        return _notify_get(cur, c)


@router.put(P + "/notification-settings")
def notify_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "webmail.use")
    d = body_json(raw)
    with db.tenant(c["org_id"]) as cur:
        v = {k: d.get(k, cur_v) for k, cur_v in _notify_get(cur, c).items() if k != "updated_at"}
        for k in ("new_mail", "mentions", "assignments", "campaign_done"):
            if not isinstance(v[k], bool):
                _invalid(k)
        if v["digest"] not in ("off", "daily", "weekly"):
            _invalid("digest")
        cols = list(NOTIFY_DEFAULT)
        cur.execute(f"""INSERT INTO ccm.webmail_notification_settings(org_id, user_id, {', '.join(cols)}) VALUES (%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (org_id, user_id) DO UPDATE SET {', '.join(f'{k} = EXCLUDED.{k}' for k in cols)}, updated_at = now()""",
                    (c["org_id"], c["user_id"], *[v[k] for k in cols]))
        return _notify_get(cur, c)
