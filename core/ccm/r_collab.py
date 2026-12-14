"""Strang Zusammenarbeit: interne Kommentare mit Erwähnungen, Benachrichtigungen, Zuweisung, Bearbeitungsstatus, Verlauf,
gemeinsame Entwürfe (Teilen, weiche Sperre), Freigabeprozess vor dem Versand, Änderungsabfrage (Polling).
Vertrag: api/fragments/collab.yaml. Alle Pfade unter /api/collab.

Elemente werden generisch adressiert: (item_kind, item_id) mit conversation | message | mailbox_thread
('<mailbox_id>:<thread key>', nur Formatprüfung – Existenz/Zugriff prüft das spätere IMAP-Gateway).
Kommentare sind intern: nie Teil einer Mail, eigene Tabelle, nie im Versandweg.

Einbindung in den Versand (/api/messages/{id}/send, /schedule, PATCH): nur über docs/patches/collab-send-approval.patch,
der `approval_gate`, `approval_rule` und `draft_edit_guard` aus diesem Modul aufruft. Freigegebene Sendungen laufen
ausschließlich über ccm.enqueue_message (ccm.collab_approval_execute)."""
from __future__ import annotations

import base64
import html
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import nh3
import psycopg
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from . import db
from .app import (raw_body, LIMIT, Fail, _check, _inbox_on, _load_msg, audit, body_json, client_ip, ctx, dec_cursor,
                  enc_cursor, lim, need)
from .security import fingerprint, ip_prefix

router = APIRouter()

KINDS = ("conversation", "message", "mailbox_thread")
STATUSES = ("open", "in_progress", "waiting", "done")            # Werte wie die Lovable-Oberfläche (Feld "state")
PREF_KEYS = ("new_mail", "mentions", "assignments", "campaign_done", "digest")
PREF_OF = {"mention": "mentions", "assignment": "assignments", "status_change": "assignments",
           "comment_on_assigned": "assignments"}
MAX_TAGS = 20
_TAG = re.compile(r"^[^\x00-\x1f\x7f,]{1,40}$")
MAX_SNOOZE = timedelta(days=366)
RULES = ("none", "all_external", "marketing_only", "role_sender")
EDIT_WINDOW = timedelta(minutes=15)
LOCK_TTL = timedelta(minutes=2)
MAX_COMMENT = 10_000
MAX_MENTIONS = 20
POLL_AFTER_S = 15
CHANGES_OVERLAP = timedelta(seconds=10)
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_ITEM_RE = {"conversation": re.compile(rf"^{_UUID}$"), "message": re.compile(rf"^{_UUID}$"),
            "mailbox_thread": re.compile(rf"^{_UUID}:[A-Za-z0-9._~@+=-]{{1,200}}$")}
_MENTION = re.compile(r"@\[([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})\]")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Fehlercodes dieses Strangs, die db.STATUS nicht kennt (dort 400)
CODES = {"invalid": 422, "conflict": 409, "approval_pending": 409, "approval_not_pending": 409, "approval_closed": 409,
         "edit_window_closed": 409, "append_only": 409, "not_a_draft": 409}


# =====================================================================================================
# Hilfen
# =====================================================================================================
def _remap(e: Fail) -> Fail:
    if e.status == 400 and e.code in CODES:
        return Fail(CODES[e.code], e.code, e.details)
    return e


@contextmanager
def _tx(org: str):
    try:
        with db.tenant(org) as cur:
            yield cur
    except Fail as e:
        raise _remap(e) from None


def _q(cur, sql: str, args=()):
    """Ausführen und SQL-Fehler (ccm:<code>) sofort in Fail übersetzen (auch innerhalb fremder Transaktionen, z. B. /send)."""
    try:
        cur.execute(sql, args)
    except psycopg.Error as e:
        try:
            db._translate(e)
        except Fail as f:
            raise _remap(f) from None


def _uuid(v, field: str = "id") -> str:
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _cur_enc(at: datetime, key: str) -> str:
    return base64.urlsafe_b64encode(f"{at.isoformat()}|{key}".encode()).decode()


def _cur_dec(c: str | None):
    if not c:
        return None
    try:
        at, key = base64.urlsafe_b64decode(c.encode()).decode().split("|", 1)
        return datetime.fromisoformat(at), key
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {"cursor": "invalid"}}) from None


def _plain(v, field: str, maxlen: int, errs: dict, required: bool = False) -> str | None:
    """Einfacher Text (Entscheidungskommentar): ohne Steuerzeichen, Zeilenumbrüche erlaubt; Ausgabe immer als Text."""
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs[field] = "required"
        return None
    if not isinstance(v, str) or len(v) > maxlen or _CTRL.search(v):
        errs[field] = "invalid"
        return None
    return v.strip()


def _members(cur, org: str) -> dict[str, dict]:
    _q(cur, "SELECT * FROM ccm.collab_members(%s)", (org,))
    return {str(r["user_id"]): r for r in cur.fetchall()}


def _names(cur, org: str, ids) -> dict[str, dict]:
    ids = sorted({str(x) for x in ids if x})
    if not ids:
        return {}
    _q(cur, "SELECT * FROM ccm.collab_user_names(%s, %s::uuid[])", (org, ids))
    return {str(r["user_id"]): {"user_id": str(r["user_id"]), "display_name": r["display_name"], "active": r["active"]}
            for r in cur.fetchall()}


def _person(names: dict, uid) -> dict | None:
    if not uid:
        return None
    return names.get(str(uid)) or {"user_id": str(uid), "display_name": None, "active": False}


def _actor(cur, org: str, user) -> dict | None:
    _q(cur, "SELECT * FROM ccm.collab_actor(%s,%s)", (org, str(user)))
    return cur.fetchone()


# ---------------------------------------------------------------- Elemente
def _item_check(cur, c: dict, kind: str, item_id: str, write: bool = False) -> str:
    """Art und ID prüfen, Leserecht für die Art verlangen, Existenz per RLS (fremde/unbekannte IDs -> 404)."""
    if kind not in KINDS:
        raise Fail(404, "not_found")
    item_id = (item_id or "").lower() if kind != "mailbox_thread" else (item_id or "")
    if kind == "mailbox_thread":
        head, _, tail = item_id.partition(":")
        item_id = head.lower() + ":" + tail if tail else item_id
    if not _ITEM_RE[kind].match(item_id):
        raise Fail(404, "not_found")
    if kind == "conversation":
        need(c, "inbox.read")
        _inbox_on(cur, c["org_id"])
        cur.execute("SELECT 1 FROM ccm.conversations WHERE conversation_id = %s", (item_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
    elif kind == "message":
        need(c, "messages.read")
        cur.execute("SELECT 1 FROM ccm.messages WHERE message_id = %s AND mailbox_folder <> 'deleted'", (item_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
    else:
        # Persönliche/gemeinsame Postfächer: Zugriff je Postfach prüft das IMAP-Gateway (folgt). Bis dahin nur Format + Leserecht.
        need(c, "messages.read")
    return item_id


def _titles(cur, refs) -> dict[tuple, str | None]:
    conv = [i for k, i in refs if k == "conversation"]
    msg = [i for k, i in refs if k == "message"]
    out: dict = {}
    if conv:
        cur.execute("SELECT conversation_id::text AS id, subject FROM ccm.conversations WHERE conversation_id = ANY(%s::uuid[])",
                    (conv,))
        out.update({("conversation", r["id"]): r["subject"] for r in cur.fetchall()})
    if msg:
        cur.execute("""SELECT message_id::text AS id, subject FROM ccm.messages
                        WHERE message_id = ANY(%s::uuid[]) AND mailbox_folder <> 'deleted'""", (msg,))
        out.update({("message", r["id"]): r["subject"] for r in cur.fetchall()})
    return out


def _activity(cur, c: dict, kind: str, item_id: str, what: str, data: dict | None = None):
    import json
    cur.execute("""INSERT INTO ccm.collab_activity(org_id, item_kind, item_id, actor_id, kind, data)
                   VALUES (%s,%s,%s,%s,%s,%s)""", (c["org_id"], kind, item_id, c["user_id"], what, json.dumps(data or {})))


def _notify(cur, c: dict, members: dict, users, what: str, kind: str, item_id: str, data: dict | None = None) -> int:
    """Benachrichtigung an aktive Mitglieder, nie an die handelnde Person. Keine Inhalte in data."""
    import json
    targets = sorted({str(u) for u in users if u and str(u) in members and str(u) != str(c["user_id"])})
    col = PREF_OF.get(what)
    if col and targets:                       # Einstellungen der Person (ccm.notification_prefs), Standard: an
        cur.execute(f"SELECT user_id::text AS u FROM ccm.notification_prefs WHERE user_id = ANY(%s::uuid[]) AND NOT {col}",
                    (targets,))
        off = {r["u"] for r in cur.fetchall()}
        targets = [u for u in targets if u not in off]
    for u in targets:
        cur.execute("""INSERT INTO ccm.notifications(org_id, user_id, kind, item_kind, item_id, actor_id, data)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""", (c["org_id"], u, what, kind, item_id, c["user_id"], json.dumps(data or {})))
    return len(targets)


def _item_state(cur, kind: str, item_id: str) -> dict | None:
    cur.execute("SELECT * FROM ccm.collab_items WHERE item_kind = %s AND item_id = %s", (kind, item_id))
    return cur.fetchone()


# ---------------------------------------------------------------- Markdown-lite -> sicheres HTML
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\((https?://[^\s()<>\"]{1,1000})\)")
_AUTOLINK = re.compile(r"(?<![\w/])(https?://[^\s<>\"]{1,1000}[^\s<>\".,;:!?)\]])")
_CODE = re.compile(r"`([^`\n]{1,500})`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITAL = re.compile(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])")
SAFE_TAGS = {"p", "br", "strong", "em", "code", "a", "ul", "li", "span"}
SAFE_ATTRS = {"a": {"href"}, "span": {"class", "data-user-id"}}


def render_comment(src: str, names: dict[str, str]) -> str:
    """Markdown-lite: **fett**, *kursiv*, `Code`, [Text](https://…), nackte https-Links, Listen mit „- “, Absätze,
    Erwähnungen @[user_id]. Erst alles escapen, dann eigene Tags, am Ende nh3 mit enger Positivliste."""
    keep: list[str] = []

    def hold(s: str) -> str:
        keep.append(s)
        return f"\x00{len(keep) - 1}\x00"

    def inline(t: str) -> str:
        t = html.escape(t, quote=True)
        t = _CODE.sub(lambda m: hold(f"<code>{m.group(1)}</code>"), t)
        t = _LINK.sub(lambda m: hold(f'<a href="{m.group(2)}">{m.group(1)}</a>'), t)
        t = _AUTOLINK.sub(lambda m: hold(f'<a href="{m.group(1)}">{m.group(1)}</a>'), t)
        t = _MENTION.sub(lambda m: hold(f'<span class="mention" data-user-id="{m.group(1).lower()}">@'
                                        f'{html.escape(names.get(m.group(1).lower()) or "?")}</span>'), t)
        t = _BOLD.sub(r"<strong>\1</strong>", t)
        t = _ITAL.sub(r"<em>\1</em>", t)
        return t

    src = (src or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    blocks, para, items = [], [], []

    def flush():
        if para:
            blocks.append("<p>" + "<br>".join(inline(x) for x in para) + "</p>")
            para.clear()
        if items:
            blocks.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ul>")
            items.clear()

    for line in src.split("\n"):
        s = line.strip()
        if not s:
            flush()
        elif s.startswith(("- ", "* ")):
            if para:
                flush()
            items.append(s[2:].strip())
        else:
            if items:
                flush()
            para.append(s)
    flush()
    out = "".join(blocks)
    while "\x00" in out:
        out = re.sub(r"\x00(\d+)\x00", lambda m: keep[int(m.group(1))], out)
    return nh3.clean(out, tags=SAFE_TAGS, attributes=SAFE_ATTRS, url_schemes={"http", "https"},
                     link_rel="noopener noreferrer nofollow", strip_comments=True)


def _mentions(src: str, members: dict, extra=None) -> list[str]:
    """Erwähnungen aus den Tokens @[user_id] im Text und aus der Liste mentions[] (Lovable sendet sie getrennt)."""
    ids = []
    if extra is not None and (not isinstance(extra, list) or len(extra) > MAX_MENTIONS * 2):
        raise Fail(422, "invalid", {"fields": {"mentions": "invalid"}})
    for m in _MENTION.findall(src or "") + [str(x) for x in (extra or [])]:
        u = m.lower()
        if u not in ids:
            ids.append(u)
    if len(ids) > MAX_MENTIONS:
        raise Fail(422, "invalid", {"fields": {"body": "too_many_mentions"}})
    bad = [u for u in ids if u not in members]
    if bad:
        # Nichtmitglieder, deaktivierte Mitglieder und Personen anderer Organisationen: gleiche Antwort
        raise Fail(422, "invalid", {"fields": {"body": "mention_invalid"}, "invalid_mentions": bad})
    return ids


def _body(d: dict) -> str:
    b = d.get("body")
    if not isinstance(b, str) or not b.strip():
        raise Fail(422, "invalid", {"fields": {"body": "required"}})
    if len(b) > MAX_COMMENT or _CTRL.search(b.replace("\t", "")):
        raise Fail(422, "invalid", {"fields": {"body": "invalid"}})
    return b.strip()


# =====================================================================================================
# Mitglieder (Erwähnungen, Zuweisung) und Einstellungen
# =====================================================================================================
@router.get("/api/collab/members")
def members_list(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        rows = list(_members(cur, c["org_id"]).values())
    return {"items": [{"user_id": str(r["user_id"]), "display_name": r["display_name"], "role": r["role"],
                       "is_approver": r["is_approver"], "is_me": str(r["user_id"]) == str(c["user_id"])} for r in rows],
            "next_cursor": None}


def _settings_out(cur, c: dict) -> dict:
    cur.execute("SELECT * FROM ccm.collab_settings")
    s = cur.fetchone() or {"require_approval_for": "none", "approver_ids": [], "approvers_exempt": True, "updated_at": None,
                           "updated_by": None}
    members = _members(cur, c["org_id"])
    me = members.get(str(c["user_id"])) or {}
    rule = s["require_approval_for"]
    if rule == "none" or (s["approvers_exempt"] and me.get("is_approver")):
        applies = "never"
    elif rule == "role_sender":
        applies = "always" if c["role"] == "sender" else "never"
    else:
        applies = "depends"                       # extern / Werbung-Serienversand: je Nachricht
    return {"require_approval_for": rule, "approvers_exempt": s["approvers_exempt"],
            "approver_ids": [str(x) for x in s["approver_ids"]],
            "approvers": [{"user_id": str(m["user_id"]), "display_name": m["display_name"], "role": m["role"]}
                          for m in members.values() if m["is_approver"]],
            "me_is_approver": bool(me.get("is_approver")), "applies_to_me": applies,
            "updated_at": s["updated_at"], "realtime": {"mode": "polling", "poll_after_s": POLL_AFTER_S},
            "lock_ttl_s": int(LOCK_TTL.total_seconds()), "comment_edit_window_s": int(EDIT_WINDOW.total_seconds()),
            "email_digest": {"enabled": False, "reason": "not_available_yet"}}


@router.get("/api/collab/settings")
def settings_get(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        return _settings_out(cur, c)


@router.put("/api/collab/settings")
def settings_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw, 10_000)
    errs: dict = {}
    sets: dict = {}
    if "require_approval_for" in d:
        if d["require_approval_for"] not in RULES:
            errs["require_approval_for"] = "invalid"
        sets["require_approval_for"] = d["require_approval_for"]
    if "approvers_exempt" in d:
        if not isinstance(d["approvers_exempt"], bool):
            errs["approvers_exempt"] = "invalid"
        sets["approvers_exempt"] = d["approvers_exempt"]
    ids = None
    if "approver_ids" in d:
        v = d["approver_ids"]
        if not isinstance(v, list) or len(v) > 50:
            errs["approver_ids"] = "invalid"
        else:
            try:
                ids = sorted({str(uuid.UUID(str(x))) for x in v})
            except ValueError:
                errs["approver_ids"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tx(c["org_id"]) as cur:
        if ids is not None:
            members = _members(cur, c["org_id"])
            if any(i not in members for i in ids):
                raise Fail(422, "invalid", {"fields": {"approver_ids": "not_a_member"}})
            sets["approver_ids"] = ids
        if sets:
            cur.execute("SELECT 1 FROM ccm.collab_settings")
            if cur.fetchone():
                assign = ", ".join(f"{k} = %s" + ("::uuid[]" if k == "approver_ids" else "") for k in sets)
                cur.execute(f"UPDATE ccm.collab_settings SET {assign}, updated_by = %s, updated_at = now()",
                            list(sets.values()) + [c["user_id"]])
            else:
                cols = list(sets)
                vals = ", ".join("%s::uuid[]" if k == "approver_ids" else "%s" for k in cols)
                cur.execute(f"INSERT INTO ccm.collab_settings(org_id, {', '.join(cols)}, updated_by) VALUES (%s, {vals}, %s)",
                            [c["org_id"]] + list(sets.values()) + [c["user_id"]])
            audit(cur, c, "collab.settings", "org", c["org_id"],
                  {"fields": sorted(sets), "rule": sets.get("require_approval_for"),
                   "approvers": len(ids) if ids is not None else None}, req)
        return _settings_out(cur, c)


# =====================================================================================================
# Elemente: Zustand, Zuweisung, Status, Listen („Mir zugewiesen“, „Nicht zugewiesen“)
# =====================================================================================================
def _approval_brief(cur, kind: str, item_id: str) -> dict | None:
    """Letzte Freigabeanfrage des Elements (Nachricht; bei Unterhaltungen die der neuesten Antwort). Abgebrochene oder
    zurückgezogene Anfragen gelten als keine (Lovable kennt nur pending | approved | rejected)."""
    cols = "a.approval_id, a.message_id, a.status, a.approver_id, a.decided_by, a.requested_by, a.requested_at, a.note"
    if kind == "message":
        cur.execute(f"SELECT {cols} FROM ccm.approval_requests a WHERE a.message_id = %s ORDER BY a.requested_at DESC LIMIT 1",
                    (item_id,))
    elif kind == "conversation":
        cur.execute(f"""SELECT {cols} FROM ccm.approval_requests a JOIN ccm.messages m USING (message_id)
                         WHERE m.conversation_id = %s AND m.mailbox_folder <> 'deleted'
                         ORDER BY a.requested_at DESC LIMIT 1""", (item_id,))
    else:
        return None
    a = cur.fetchone()
    return a if a and a["status"] in ("pending", "approved", "rejected") else None


def _state_out(cur, c: dict, kind: str, item_id: str, names: dict | None = None) -> dict:
    """Lesemodell je Element (wie die Lovable-Oberfläche): state, assignee_id, starred, tags, snoozed_until, approval."""
    st = _item_state(cur, kind, item_id) or {}
    cur.execute("SELECT count(*) AS n FROM ccm.collab_comments WHERE item_kind = %s AND item_id = %s AND deleted_at IS NULL",
                (kind, item_id))
    n = cur.fetchone()["n"]
    starred, snoozed = False, None
    if kind == "conversation":
        cur.execute("SELECT 1 FROM ccm.collab_stars WHERE user_id = %s AND item_kind = %s AND item_id = %s",
                    (c["user_id"], kind, item_id))
        starred = cur.fetchone() is not None
        cur.execute("""SELECT snoozed_until FROM ccm.collab_snoozes WHERE user_id = %s AND item_kind = %s AND item_id = %s
                          AND snoozed_until > now()""", (c["user_id"], kind, item_id))
        r = cur.fetchone()
        snoozed = r["snoozed_until"] if r else None
    ap = _approval_brief(cur, kind, item_id)
    names = names if names is not None else _names(cur, c["org_id"], [st.get("assignee_id"), st.get("assigned_by"),
                                                                       st.get("status_changed_by"),
                                                                       ap and ap["requested_by"]])
    who = (ap["decided_by"] or ap["approver_id"]) if ap else None
    return {"item_kind": kind, "item_id": item_id, "state": st.get("status", "open"),
            "assignee_id": str(st["assignee_id"]) if st.get("assignee_id") else None,
            "starred": starred, "tags": list(st.get("tags") or []), "snoozed_until": snoozed,
            "approval": {"approval_id": str(ap["approval_id"]), "message_id": str(ap["message_id"]), "status": ap["status"],
                         "approver_id": str(who) if who else None,
                         "requested_by": _person(names, ap["requested_by"]), "requested_at": ap["requested_at"],
                         "note": ap["note"]} if ap else None,
            "assignee": _person(names, st.get("assignee_id")), "assigned_by": _person(names, st.get("assigned_by")),
            "assigned_at": st.get("assigned_at"), "state_changed_by": _person(names, st.get("status_changed_by")),
            "state_changed_at": st.get("status_changed_at"), "comment_count": n, "updated_at": st.get("updated_at")}


@router.get("/api/collab/items/{kind}/{item_id}")
def item_get(req: Request, kind: str, item_id: str):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        return _state_out(cur, c, kind, item_id)


@router.put("/api/collab/items/{kind}/{item_id}/assignment")
def item_assign(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "collab.assign")
    d = body_json(raw, 1000)
    if "assignee_id" not in d:
        raise Fail(422, "invalid", {"fields": {"assignee_id": "required"}})
    new = _uuid(d["assignee_id"], "assignee_id") if d["assignee_id"] is not None else None
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        members = _members(cur, c["org_id"])
        if new and new not in members:
            raise Fail(422, "invalid", {"fields": {"assignee_id": "not_a_member"}})
        cur.execute("""INSERT INTO ccm.collab_items(org_id, item_kind, item_id) VALUES (%s,%s,%s)
                       ON CONFLICT (org_id, item_kind, item_id) DO NOTHING""", (c["org_id"], kind, item_id))
        cur.execute("SELECT assignee_id FROM ccm.collab_items WHERE item_kind = %s AND item_id = %s FOR UPDATE", (kind, item_id))
        old = cur.fetchone()["assignee_id"]
        old = str(old) if old else None
        if old != new:
            cur.execute("""UPDATE ccm.collab_items SET assignee_id = %s, assigned_by = %s, assigned_at = now(), updated_at = now()
                            WHERE item_kind = %s AND item_id = %s""", (new, c["user_id"], kind, item_id))
            _activity(cur, c, kind, item_id, "assigned" if new else "unassigned", {"from": old, "to": new})
            if new:
                _notify(cur, c, members, [new], "assignment", kind, item_id, {"from": old})
            audit(cur, c, "collab.assigned", kind, item_id, {"assigned": bool(new)}, req)
        return _state_out(cur, c, kind, item_id)


@router.put("/api/collab/items/{kind}/{item_id}/state")
@router.put("/api/collab/items/{kind}/{item_id}/status")
def item_status(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    """{state: open | in_progress | waiting | done} ({status} wird ebenfalls angenommen)."""
    c = ctx(req)
    need(c, "collab.assign")
    d = body_json(raw, 1000)
    st = d.get("state", d.get("status"))
    if st not in STATUSES:
        raise Fail(422, "invalid", {"fields": {"state": "invalid"}})
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        cur.execute("""INSERT INTO ccm.collab_items(org_id, item_kind, item_id) VALUES (%s,%s,%s)
                       ON CONFLICT (org_id, item_kind, item_id) DO NOTHING""", (c["org_id"], kind, item_id))
        cur.execute("SELECT status, assignee_id FROM ccm.collab_items WHERE item_kind = %s AND item_id = %s FOR UPDATE",
                    (kind, item_id))
        row = cur.fetchone()
        if row["status"] != st:
            cur.execute("""UPDATE ccm.collab_items SET status = %s, status_changed_by = %s,
                                  status_changed_at = now(), updated_at = now() WHERE item_kind = %s AND item_id = %s""",
                        (st, c["user_id"], kind, item_id))
            _activity(cur, c, kind, item_id, "status", {"from": row["status"], "to": st})
            if row["assignee_id"]:
                _notify(cur, c, _members(cur, c["org_id"]), [row["assignee_id"]], "status_change", kind, item_id,
                        {"from": row["status"], "to": st})
            audit(cur, c, "collab.status", kind, item_id, {"from": row["status"], "to": st}, req)
        return _state_out(cur, c, kind, item_id)


def _conv_only(kind: str):
    if kind != "conversation":
        raise Fail(422, "invalid", {"fields": {"kind": "conversation_only"}})


@router.put("/api/collab/items/{kind}/{item_id}/star")
def item_star(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    """Persönliche Markierung (nur Org-Posteingang). Jede Person mit Leserecht."""
    c = ctx(req)
    d = body_json(raw, 1000)
    if not isinstance(d.get("starred"), bool):
        raise Fail(422, "invalid", {"fields": {"starred": "required"}})
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        _conv_only(kind)
        if d["starred"]:
            cur.execute("""INSERT INTO ccm.collab_stars(org_id, user_id, item_kind, item_id) VALUES (%s,%s,%s,%s)
                           ON CONFLICT DO NOTHING""", (c["org_id"], c["user_id"], kind, item_id))
        else:
            cur.execute("DELETE FROM ccm.collab_stars WHERE user_id = %s AND item_kind = %s AND item_id = %s",
                        (c["user_id"], kind, item_id))
        return _state_out(cur, c, kind, item_id)


@router.put("/api/collab/items/{kind}/{item_id}/tags")
def item_tags(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    """Schlagwörter der Organisation an einer Unterhaltung (ersetzt die Liste). Recht collab.assign."""
    c = ctx(req)
    need(c, "collab.assign")
    d = body_json(raw, 5000)
    v = d.get("tags")
    if not isinstance(v, list) or len(v) > MAX_TAGS:
        raise Fail(422, "invalid", {"fields": {"tags": "invalid"}})
    tags: list[str] = []
    for t in v:
        t = t.strip() if isinstance(t, str) else None
        if not t or not _TAG.match(t):
            raise Fail(422, "invalid", {"fields": {"tags": "invalid"}})
        if t.lower() not in {x.lower() for x in tags}:
            tags.append(t)
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        _conv_only(kind)
        cur.execute("""INSERT INTO ccm.collab_items(org_id, item_kind, item_id) VALUES (%s,%s,%s)
                       ON CONFLICT (org_id, item_kind, item_id) DO NOTHING""", (c["org_id"], kind, item_id))
        cur.execute("SELECT tags FROM ccm.collab_items WHERE item_kind = %s AND item_id = %s FOR UPDATE", (kind, item_id))
        old = list(cur.fetchone()["tags"] or [])
        if old != tags:
            cur.execute("UPDATE ccm.collab_items SET tags = %s, updated_at = now() WHERE item_kind = %s AND item_id = %s",
                        (tags, kind, item_id))
            _activity(cur, c, kind, item_id, "tags", {"added": [t for t in tags if t not in old],
                                                      "removed": [t for t in old if t not in tags]})
            audit(cur, c, "collab.tags", kind, item_id, {"count": len(tags)}, req)
        return _state_out(cur, c, kind, item_id)


@router.put("/api/collab/items/{kind}/{item_id}/snooze")
def item_snooze(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    """Persönlich zurückstellen bis {snoozed_until} (ISO mit Zeitzone, höchstens 1 Jahr) oder null = sofort zurückholen.
    Abgelaufene Einträge entfernt die Worker-Runde (ccm.collab_unsnooze); ab Ablauf gelten sie ohnehin nicht mehr."""
    c = ctx(req)
    d = body_json(raw, 1000)
    key = "snoozed_until" if "snoozed_until" in d else "until"
    if key not in d:
        raise Fail(422, "invalid", {"fields": {"snoozed_until": "required"}})
    until = None
    if d[key] is not None:
        try:
            until = datetime.fromisoformat(str(d[key]).replace("Z", "+00:00"))
            if until.tzinfo is None:
                raise ValueError
        except ValueError:
            raise Fail(422, "invalid", {"fields": {"snoozed_until": "invalid"}}) from None
        now = datetime.now(timezone.utc)
        if until <= now or until > now + MAX_SNOOZE:
            raise Fail(422, "invalid", {"fields": {"snoozed_until": "out_of_range"}})
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        _conv_only(kind)
        if until is None:
            cur.execute("DELETE FROM ccm.collab_snoozes WHERE user_id = %s AND item_kind = %s AND item_id = %s",
                        (c["user_id"], kind, item_id))
        else:
            cur.execute("""INSERT INTO ccm.collab_snoozes(org_id, user_id, item_kind, item_id, snoozed_until) VALUES (%s,%s,%s,%s,%s)
                           ON CONFLICT (org_id, user_id, item_kind, item_id) DO UPDATE SET snoozed_until = EXCLUDED.snoozed_until""",
                        (c["org_id"], c["user_id"], kind, item_id, until))
        return _state_out(cur, c, kind, item_id)


MSG_VIEWS = {"drafts": ("draft",), "outbox": ("queued", "sending"), "sent": ("sent", "partially_failed"),
             "failed": ("failed", "cancelled")}


@router.get("/api/collab/items")
def items_list(req: Request, kind: str = "conversation", assigned: str = "any", status: str = "", state: str = "",
               folder: str = "", starred: bool | None = None, tag: str = "", snoozed: str = "exclude",
               limit: int = 50, cursor: str | None = None):
    """Arbeitslisten: assigned = me | none | any | <user_id>; status = open,pending,… (Komma) oder 'active' (alles außer done).
    kind=conversation: Org-Posteingang (folder inbox|archive|spam, Standard inbox); kind=message: folder drafts|outbox|sent|failed;
    kind=mailbox_thread: nur Elemente mit Zustand (Gateway folgt).
    Nur Unterhaltungen: starred=true (eigene Sterne), tag=<Schlagwort>, snoozed=exclude (Standard) | only | include."""
    c = ctx(req)
    status = state or status
    if kind not in KINDS:
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    if snoozed not in ("exclude", "only", "include"):
        raise Fail(422, "invalid", {"fields": {"snoozed": "invalid"}})
    where, args = [], []
    if assigned == "me":
        where.append("ci.assignee_id = %s"); args.append(c["user_id"])
    elif assigned == "none":
        where.append("ci.assignee_id IS NULL")
    elif assigned != "any":
        where.append("ci.assignee_id = %s"); args.append(_uuid(assigned, "assigned"))
    if status:
        if status == "active":
            where.append("coalesce(ci.status, 'open') <> 'done'")
        else:
            sts = status.split(",")
            if any(s not in STATUSES for s in sts):
                raise Fail(422, "invalid", {"fields": {"state": "invalid"}})
            where.append("coalesce(ci.status, 'open') = ANY(%s)"); args.append(sts)
    cur_ = _cur_dec(cursor)
    n = lim(limit)
    with _tx(c["org_id"]) as cur:
        if kind == "conversation":
            need(c, "inbox.read")
            _inbox_on(cur, c["org_id"])
            f = folder or "inbox"
            if f not in ("inbox", "archive", "spam"):
                raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
            where.append("b.folder = %s"); args.append(f)
            if starred is True:
                where.append("st.user_id IS NOT NULL")
            elif starred is False:
                where.append("st.user_id IS NULL")
            if tag:
                where.append("%s = ANY(ci.tags)"); args.append(tag)
            if snoozed == "exclude":
                where.append("sz.user_id IS NULL")
            elif snoozed == "only":
                where.append("sz.user_id IS NOT NULL")
            if cur_:
                where.append("(b.last_message_at, b.conversation_id::text) < (%s, %s)"); args += list(cur_)
            args = [c["user_id"], c["user_id"]] + args
            sql = f"""SELECT b.conversation_id::text AS item_id, b.subject AS title, b.last_from, b.snippet, b.unread,
                             b.last_message_at AS at, coalesce(ci.status, 'open') AS state, ci.assignee_id,
                             st.user_id IS NOT NULL AS starred, coalesce(ci.tags, '{{}}') AS tags, sz.snoozed_until
                        FROM ccm.conversations b LEFT JOIN ccm.collab_items ci
                          ON ci.org_id = b.org_id AND ci.item_kind = 'conversation' AND ci.item_id = b.conversation_id::text
                        LEFT JOIN ccm.collab_stars st ON st.org_id = b.org_id AND st.user_id = %s
                          AND st.item_kind = 'conversation' AND st.item_id = b.conversation_id::text
                        LEFT JOIN ccm.collab_snoozes sz ON sz.org_id = b.org_id AND sz.user_id = %s
                          AND sz.item_kind = 'conversation' AND sz.item_id = b.conversation_id::text AND sz.snoozed_until > now()
                       WHERE {' AND '.join(where)} ORDER BY b.last_message_at DESC, b.conversation_id::text DESC LIMIT %s"""
        elif kind == "message":
            need(c, "messages.read")
            where.append("b.mailbox_folder = 'main'")
            if folder:
                if folder not in MSG_VIEWS:
                    raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
                where.append("b.state = ANY(%s)"); args.append(list(MSG_VIEWS[folder]))
            if cur_:
                where.append("(b.updated_at, b.message_id::text) < (%s, %s)"); args += list(cur_)
            sql = f"""SELECT b.message_id::text AS item_id, b.subject AS title, b.state, b.mode, b.created_by,
                             b.updated_at AS at, coalesce(ci.status, 'open') AS state, ci.assignee_id
                        FROM ccm.messages b LEFT JOIN ccm.collab_items ci
                          ON ci.org_id = b.org_id AND ci.item_kind = 'message' AND ci.item_id = b.message_id::text
                       WHERE {' AND '.join(where)} ORDER BY b.updated_at DESC, b.message_id::text DESC LIMIT %s"""
        else:
            need(c, "messages.read")
            where.append("ci.item_kind = 'mailbox_thread'")
            if cur_:
                where.append("(ci.updated_at, ci.item_id) < (%s, %s)"); args += list(cur_)
            sql = f"""SELECT ci.item_id, NULL::text AS title, ci.updated_at AS at, ci.status AS state, ci.assignee_id
                        FROM ccm.collab_items ci WHERE {' AND '.join(where)}
                       ORDER BY ci.updated_at DESC, ci.item_id DESC LIMIT %s"""
        cur.execute(sql, args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        names = _names(cur, c["org_id"], [r["assignee_id"] for r in rows])
    items = []
    for r in rows:
        x = {k: v for k, v in r.items() if k not in ("assignee_id", "created_by")}
        x["item_kind"] = kind
        x["assignee_id"] = str(r["assignee_id"]) if r["assignee_id"] else None
        x["assignee"] = _person(names, r["assignee_id"])
        x.setdefault("starred", False)
        x.setdefault("snoozed_until", None)
        x["tags"] = list(x.get("tags") or [])
        if "created_by" in r:
            x["created_by"] = str(r["created_by"])
        items.append(x)
    return {"items": items, "next_cursor": _cur_enc(rows[-1]["at"], rows[-1]["item_id"]) if more else None}


@router.get("/api/collab/summary")
def summary(req: Request):
    """Zähler für Navigation und Glocke."""
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("""SELECT count(*) FILTER (WHERE assignee_id = %s AND status <> 'done') AS mine_active,
                              count(*) FILTER (WHERE assignee_id = %s AND status = 'done') AS mine_done
                         FROM ccm.collab_items""", (c["user_id"], c["user_id"]))
        mine = cur.fetchone()
        unassigned = None
        if "inbox.read" in c["permissions"]:
            cur.execute("SELECT inbox_enabled FROM ccm.orgs WHERE org_id = %s", (c["org_id"],))
            if cur.fetchone()["inbox_enabled"]:
                cur.execute("""SELECT count(*) AS n FROM ccm.conversations b LEFT JOIN ccm.collab_items ci
                                 ON ci.org_id = b.org_id AND ci.item_kind = 'conversation' AND ci.item_id = b.conversation_id::text
                                WHERE b.folder = 'inbox' AND ci.assignee_id IS NULL AND coalesce(ci.status, 'open') <> 'done'""")
                unassigned = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM ccm.notifications WHERE user_id = %s AND read_at IS NULL", (c["user_id"],))
        unread = cur.fetchone()["n"]
        act = _actor(cur, c["org_id"], c["user_id"])
        to_decide = None
        if act and act["is_approver"]:
            cur.execute("SELECT count(*) AS n FROM ccm.approval_requests WHERE status = 'pending' AND requested_by <> %s",
                        (c["user_id"],))
            to_decide = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM ccm.approval_requests WHERE status = 'pending' AND requested_by = %s", (c["user_id"],))
        my_pending = cur.fetchone()["n"]
    return {"assigned_to_me_active": mine["mine_active"], "assigned_to_me_done": mine["mine_done"],
            "unassigned_inbox_active": unassigned, "notifications_unread": unread, "approvals_to_decide": to_decide,
            "my_approvals_pending": my_pending}


# =====================================================================================================
# Kommentare
# =====================================================================================================
def _comment_out(c: dict, r: dict, names: dict) -> dict:
    mine = str(r["author_id"]) == str(c["user_id"])
    until = r["created_at"] + EDIT_WINDOW
    open_ = r["deleted_at"] is None and datetime.now(timezone.utc) < until
    return {"comment_id": str(r["comment_id"]), "item_kind": r["item_kind"], "item_id": r["item_id"],
            "author": _person(names, r["author_id"]), "author_id": str(r["author_id"]), "body": r["body_md"],
            "body_md": r["body_md"], "body_html": r["body_html"],
            "mentions": [str(u) for u in r["mentions"]], "mentioned": [_person(names, u) for u in r["mentions"]], "version": r["version"], "created_at": r["created_at"],
            "edited_at": r["edited_at"], "deleted": r["deleted_at"] is not None, "deleted_at": r["deleted_at"],
            "editable_until": until if mine and open_ else None, "can_edit": mine and open_, "internal": True}


@router.get("/api/collab/items/{kind}/{item_id}/comments")
def comments_list(req: Request, kind: str, item_id: str, limit: int = 50, cursor: str | None = None):
    """Älteste zuerst (Gesprächsverlauf); next_cursor holt die folgenden."""
    c = ctx(req)
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        where, args = ["item_kind = %s", "item_id = %s"], [kind, item_id]
        if cur_:
            where.append("(created_at, comment_id) > (%s, %s::uuid)"); args += list(cur_)
        cur.execute(f"SELECT * FROM ccm.collab_comments WHERE {' AND '.join(where)} ORDER BY created_at, comment_id LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        names = _names(cur, c["org_id"], [r["author_id"] for r in rows] + [u for r in rows for u in r["mentions"]])
    return {"items": [_comment_out(c, r, names) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["comment_id"]) if more else None}


@router.post("/api/collab/items/{kind}/{item_id}/comments", status_code=201)
def comments_create(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "collab.comment")
    d = body_json(raw, 60_000)
    src = _body(d)
    LIMIT.check(f"collab_comment:{c['user_id']}", 120, 3600)
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        members = _members(cur, c["org_id"])
        ments = _mentions(src, members, d.get("mentions"))
        body = render_comment(src, {u: members[u]["display_name"] for u in ments})
        cur.execute("""INSERT INTO ccm.collab_comments(org_id, item_kind, item_id, author_id, body_md, body_html, mentions)
                       VALUES (%s,%s,%s,%s,%s,%s,%s::uuid[]) RETURNING *""",
                    (c["org_id"], kind, item_id, c["user_id"], src, body, ments))
        row = cur.fetchone()
        cid = str(row["comment_id"])
        _activity(cur, c, kind, item_id, "comment", {"comment_id": cid, "mentions": len(ments)})
        notified = _notify(cur, c, members, ments, "mention", kind, item_id, {"comment_id": cid})
        st = _item_state(cur, kind, item_id)
        if st and st["assignee_id"] and str(st["assignee_id"]) not in ments:
            notified += _notify(cur, c, members, [st["assignee_id"]], "comment_on_assigned", kind, item_id, {"comment_id": cid})
        audit(cur, c, "collab.comment", kind, item_id, {"comment_id": cid, "mentions": len(ments)}, req)
        names = _names(cur, c["org_id"], [c["user_id"]] + ments)
    out = _comment_out(c, row, names)
    out["notified"] = notified
    return out


def _own_comment(cur, c: dict, comment_id) -> dict:
    cur.execute("SELECT * FROM ccm.collab_comments WHERE comment_id = %s FOR UPDATE", (comment_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    _item_check(cur, c, r["item_kind"], r["item_id"])           # Leserecht für das Element
    if str(r["author_id"]) != str(c["user_id"]):
        raise Fail(403, "forbidden", {"reason": "not_author"})
    if r["deleted_at"] is not None or datetime.now(timezone.utc) >= r["created_at"] + EDIT_WINDOW:
        raise Fail(409, "edit_window_closed")
    return r


@router.patch("/api/collab/comments/{comment_id}")
def comments_edit(req: Request, comment_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "collab.comment")
    d = body_json(raw, 60_000)
    src = _body(d)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    with _tx(c["org_id"]) as cur:
        r = _own_comment(cur, c, comment_id)
        if r["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        members = _members(cur, c["org_id"])
        ments = _mentions(src, members, d.get("mentions"))
        body = render_comment(src, {u: members[u]["display_name"] for u in ments})
        cur.execute("""INSERT INTO ccm.collab_comment_revisions(org_id, comment_id, version, body_md, body_html, mentions, change,
                                                                changed_by)
                       VALUES (%s,%s,%s,%s,%s,%s,'edit',%s)""",
                    (c["org_id"], comment_id, r["version"], r["body_md"], r["body_html"], r["mentions"], c["user_id"]))
        _q(cur, """UPDATE ccm.collab_comments SET body_md = %s, body_html = %s, mentions = %s::uuid[], version = version + 1,
                          edited_at = now() WHERE comment_id = %s RETURNING *""", (src, body, ments, comment_id))
        row = cur.fetchone()
        _activity(cur, c, r["item_kind"], r["item_id"], "comment_edited", {"comment_id": str(comment_id)})
        new = [u for u in ments if u not in {str(x) for x in r["mentions"]}]
        _notify(cur, c, members, new, "mention", r["item_kind"], r["item_id"], {"comment_id": str(comment_id)})
        audit(cur, c, "collab.comment_edited", r["item_kind"], r["item_id"], {"comment_id": str(comment_id)}, req)
        names = _names(cur, c["org_id"], [c["user_id"]] + ments)
    return _comment_out(c, row, names)


@router.delete("/api/collab/comments/{comment_id}", status_code=204)
def comments_delete(req: Request, comment_id: uuid.UUID):
    c = ctx(req)
    need(c, "collab.comment")
    with _tx(c["org_id"]) as cur:
        r = _own_comment(cur, c, comment_id)
        cur.execute("""INSERT INTO ccm.collab_comment_revisions(org_id, comment_id, version, body_md, body_html, mentions, change,
                                                                changed_by)
                       VALUES (%s,%s,%s,%s,%s,%s,'delete',%s)""",
                    (c["org_id"], comment_id, r["version"], r["body_md"], r["body_html"], r["mentions"], c["user_id"]))
        _q(cur, """UPDATE ccm.collab_comments SET body_md = '', body_html = '', mentions = '{}', version = version + 1,
                          deleted_at = now() WHERE comment_id = %s""", (comment_id,))
        _activity(cur, c, r["item_kind"], r["item_id"], "comment_deleted", {"comment_id": str(comment_id)})
        audit(cur, c, "collab.comment_deleted", r["item_kind"], r["item_id"], {"comment_id": str(comment_id)}, req)
    return Response(status_code=204)


@router.get("/api/collab/comments/{comment_id}/history")
def comments_history(req: Request, comment_id: uuid.UUID):
    """Frühere Fassungen (vor Bearbeiten/Löschen). Nur für die verfassende Person und Inhaber/Admins (org.audit)."""
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.collab_comments WHERE comment_id = %s", (comment_id,))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        _item_check(cur, c, r["item_kind"], r["item_id"])
        if str(r["author_id"]) != str(c["user_id"]) and "org.audit" not in c["permissions"]:
            raise Fail(403, "forbidden")
        cur.execute("""SELECT version, body_md, body_html, change, changed_by, changed_at FROM ccm.collab_comment_revisions
                        WHERE comment_id = %s ORDER BY version""", (comment_id,))
        revs = cur.fetchall()
        names = _names(cur, c["org_id"], [x["changed_by"] for x in revs])
    return {"comment_id": str(comment_id), "current": {"version": r["version"], "deleted": r["deleted_at"] is not None},
            "items": [{**x, "changed_by": _person(names, x["changed_by"])} for x in revs]}


# =====================================================================================================
# Verlauf (Kommentare, Zuweisung, Status, Freigaben, Mail-Ereignisse) – nur lesen
# =====================================================================================================
def _mail_events(cur, kind: str, item_id: str) -> list[dict]:
    ev = []
    if kind == "conversation":
        cur.execute("""SELECT inbound_id::text AS id, received_at AS at, from_name, from_email FROM ccm.inbound_messages
                        WHERE conversation_id = %s AND fetch_status = 'fetched' ORDER BY received_at DESC LIMIT 500""", (item_id,))
        ev += [{"key": "m:in:" + r["id"], "at": r["at"], "type": "mail_received", "actor": None,
                "data": {"inbound_id": r["id"], "from": {"name": r["from_name"], "email": r["from_email"]}}} for r in cur.fetchall()]
        cur.execute("""SELECT message_id::text AS id, queued_at AS at, queued_by, state FROM ccm.messages
                        WHERE conversation_id = %s AND state <> 'draft' AND queued_at IS NOT NULL
                          AND mailbox_folder <> 'deleted' ORDER BY queued_at DESC LIMIT 500""", (item_id,))
        ev += [{"key": "m:out:" + r["id"], "at": r["at"], "type": "mail_sent", "actor": r["queued_by"],
                "data": {"message_id": r["id"], "state": r["state"]}} for r in cur.fetchall()]
    elif kind == "message":
        cur.execute("SELECT created_at, created_by, queued_at, queued_by, state FROM ccm.messages WHERE message_id = %s", (item_id,))
        m = cur.fetchone()
        if m:
            ev.append({"key": "m:created", "at": m["created_at"], "type": "draft_created", "actor": m["created_by"], "data": {}})
            if m["queued_at"]:
                ev.append({"key": "m:queued", "at": m["queued_at"], "type": "mail_queued", "actor": m["queued_by"],
                           "data": {"state": m["state"]}})
            cur.execute("SELECT min(sent_at) AS first, max(sent_at) AS last FROM ccm.send_jobs WHERE message_id = %s", (item_id,))
            s = cur.fetchone()
            if s and s["first"]:
                cur.execute("SELECT status, count(*) AS n FROM ccm.message_recipients WHERE message_id = %s GROUP BY status",
                            (item_id,))
                ev.append({"key": "m:sent", "at": s["first"], "type": "mail_sent", "actor": None,
                           "data": {"by_status": {r["status"]: r["n"] for r in cur.fetchall()}, "last_sent_at": s["last"]}})
    return ev


@router.get("/api/collab/items/{kind}/{item_id}/timeline")
@router.get("/api/collab/items/{kind}/{item_id}/history")
def timeline(req: Request, kind: str, item_id: str, limit: int = 50, cursor: str | None = None):
    """Neueste zuerst. Einträge: type = comment | comment_edited | comment_deleted | assigned | unassigned | status |
    approval_* | draft_* | mail_received | mail_sent | mail_queued | draft_created."""
    c = ctx(req)
    n = lim(limit)
    cur_ = _cur_dec(cursor)
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        where, args = ["item_kind = %s", "item_id = %s"], [kind, item_id]
        if cur_:
            where.append("(at, 'a:' || lpad(activity_id::text, 20, '0')) < (%s, %s)"); args += list(cur_)
        cur.execute(f"""SELECT activity_id, actor_id, kind, data, at FROM ccm.collab_activity WHERE {' AND '.join(where)}
                         ORDER BY at DESC, activity_id DESC LIMIT %s""", args + [n + 1])
        acts = [{"key": "a:" + str(r["activity_id"]).zfill(20), "at": r["at"], "type": r["kind"], "actor": r["actor_id"],
                 "data": r["data"]} for r in cur.fetchall()]
        mails = _mail_events(cur, kind, item_id)
        if cur_:
            mails = [e for e in mails if (e["at"], e["key"]) < cur_]
        allv = sorted(acts + mails, key=lambda e: (e["at"], e["key"]), reverse=True)
        more = len(allv) > n
        allv = allv[:n]
        cids = [e["data"].get("comment_id") for e in allv if e["type"] == "comment" and e["data"].get("comment_id")]
        comments = {}
        if cids:
            cur.execute("SELECT comment_id::text AS id, body_html, deleted_at FROM ccm.collab_comments WHERE comment_id = ANY(%s::uuid[])",
                        (cids,))
            comments = {r["id"]: r for r in cur.fetchall()}
        ids = [e["actor"] for e in allv] + [e["data"].get(k) for e in allv for k in ("from", "to")
                                             if e["type"] in ("assigned", "unassigned")]
        names = _names(cur, c["org_id"], ids)
    items = []
    for e in allv:
        x = {"id": e["key"], "key": e["key"], "at": e["at"], "action": e["type"], "type": e["type"],
             "actor": _person(names, e["actor"]), "data": e["data"]}
        if e["type"] in ("assigned", "unassigned"):
            x["data"] = {"from": _person(names, e["data"].get("from")), "to": _person(names, e["data"].get("to"))}
        if e["type"] == "comment":
            cm = comments.get(e["data"].get("comment_id"))
            x["comment"] = {"body_html": cm["body_html"], "deleted": cm["deleted_at"] is not None} if cm else None
        items.append(x)
    return {"items": items, "next_cursor": _cur_enc(allv[-1]["at"], allv[-1]["key"]) if more else None}


# =====================================================================================================
# Benachrichtigungen
# =====================================================================================================
@router.get("/api/collab/notifications")
def notifications_list(req: Request, unread: bool | None = None, limit: int = 30, cursor: str | None = None):
    c = ctx(req)
    n = lim(limit)
    where, args = ["user_id = %s"], [c["user_id"]]
    if unread is True:
        where.append("read_at IS NULL")
    elif unread is False:
        where.append("read_at IS NOT NULL")
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(created_at, notification_id) < (%s, %s::uuid)"); args += list(cur_)
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""SELECT * FROM ccm.notifications WHERE {' AND '.join(where)}
                         ORDER BY created_at DESC, notification_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        names = _names(cur, c["org_id"], [r["actor_id"] for r in rows])
        titles = _titles(cur, {(r["item_kind"], r["item_id"]) for r in rows})
    items = [{"notification_id": str(r["notification_id"]), "kind": r["kind"], "item_kind": r["item_kind"], "item_id": r["item_id"],
              "item_title": titles.get((r["item_kind"], r["item_id"])), "actor": _person(names, r["actor_id"]),
              "data": r["data"], "created_at": r["created_at"], "read_at": r["read_at"]} for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["notification_id"]) if more else None}


@router.get("/api/collab/notifications/unread-count")
def notifications_unread(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.notifications WHERE user_id = %s AND read_at IS NULL", (c["user_id"],))
        return {"unread": cur.fetchone()["n"]}


@router.post("/api/collab/notifications/read")
def notifications_read(req: Request, raw: bytes = Depends(raw_body)):
    """{ids: [...]} oder {all: true}; optional {read: false} zum Zurücksetzen einzelner Einträge."""
    c = ctx(req)
    d = body_json(raw, 20_000)
    read = d.get("read", True)
    if not isinstance(read, bool):
        raise Fail(422, "invalid", {"fields": {"read": "invalid"}})
    with _tx(c["org_id"]) as cur:
        if d.get("all") is True:
            if not read:
                raise Fail(422, "invalid", {"fields": {"all": "invalid"}})
            cur.execute("UPDATE ccm.notifications SET read_at = now() WHERE user_id = %s AND read_at IS NULL", (c["user_id"],))
        else:
            ids = d.get("ids")
            if not isinstance(ids, list) or not 1 <= len(ids) <= 200:
                raise Fail(422, "invalid", {"fields": {"ids": "invalid"}})
            ids = [_uuid(x, "ids") for x in ids]
            cur.execute(f"""UPDATE ccm.notifications SET read_at = {'coalesce(read_at, now())' if read else 'NULL'}
                             WHERE user_id = %s AND notification_id = ANY(%s::uuid[])""", (c["user_id"], ids))
        changed = cur.rowcount
        cur.execute("SELECT count(*) AS n FROM ccm.notifications WHERE user_id = %s AND read_at IS NULL", (c["user_id"],))
        return {"changed": changed, "unread": cur.fetchone()["n"]}


# =====================================================================================================
# Gemeinsame Entwürfe: Teilen, weiche Sperre (2 Minuten, Lebenszeichen), Zusammenarbeitszustand
# =====================================================================================================
def _draft(cur, c: dict, message_id, lock: bool = False) -> tuple[dict, dict]:
    need(c, "messages.read")
    m = _load_msg(cur, message_id, lock=lock)
    cur.execute("SELECT * FROM ccm.collab_drafts WHERE message_id = %s", (message_id,))
    d = cur.fetchone() or {"shared_with": [], "shared_by": None, "shared_at": None, "lock_user": None, "lock_expires_at": None,
                           "lock_acquired_at": None, "updated_at": None}
    return m, d


def _shared_with_me(c: dict, m: dict, d: dict) -> bool:
    """Darf c diesen Entwurf mitbearbeiten? Erstellerin oder in shared_with."""
    return str(m["created_by"]) == str(c["user_id"]) or str(c["user_id"]) in {str(x) for x in (d.get("shared_with") or [])}


def _lock_active(d: dict) -> bool:
    return bool(d.get("lock_user")) and d["lock_expires_at"] > datetime.now(timezone.utc)


def _draft_out(cur, c: dict, m: dict, d: dict) -> dict:
    cur.execute("SELECT last_edited_by FROM ccm.messages WHERE message_id = %s", (m["message_id"],))
    le = cur.fetchone()["last_edited_by"] or m["created_by"]
    cur.execute("""SELECT approval_id, status, requested_by, requested_at FROM ccm.approval_requests WHERE message_id = %s
                    ORDER BY requested_at DESC LIMIT 1""", (m["message_id"],))
    ap = cur.fetchone()
    rule = None
    if m["state"] == "draft":
        _q(cur, "SELECT ccm.collab_approval_rule(%s,%s,%s) AS r", (c["org_id"], c["user_id"], m["message_id"]))
        rule = cur.fetchone()["r"]
    sw = [str(x) for x in (d.get("shared_with") or [])]
    names = _names(cur, c["org_id"], [m["created_by"], d.get("shared_by"), d.get("lock_user"), le, ap and ap["requested_by"]] + sw)
    active = _lock_active(d)
    mine = str(m["created_by"]) == str(c["user_id"])
    return {"message_id": str(m["message_id"]), "state": m["state"], "version": m["version"], "subject": m["subject"],
            "created_by": _person(names, m["created_by"]), "updated_at": m["updated_at"],
            "last_edited_by": _person(names, le), "shared": bool(sw), "user_ids": sw,
            "shared_with": [_person(names, x) for x in sw], "shared_by": _person(names, d.get("shared_by")),
            "shared_at": d.get("shared_at"),
            "lock": {"user": _person(names, d["lock_user"]), "acquired_at": d.get("lock_acquired_at"),
                     "expires_at": d["lock_expires_at"], "mine": str(d["lock_user"]) == str(c["user_id"])} if active else None,
            "can_edit": m["state"] == "draft" and "messages.write" in c["permissions"] and _shared_with_me(c, m, d)
                        and (not active or str(d["lock_user"]) == str(c["user_id"])),
            "can_share": m["state"] == "draft" and "messages.write" in c["permissions"] and (mine or c["role"] in ("owner", "admin")),
            "approval_required": rule,
            "latest_approval": {"approval_id": str(ap["approval_id"]), "status": ap["status"],
                                "requested_by": _person(names, ap["requested_by"]), "requested_at": ap["requested_at"]} if ap else None}


@router.get("/api/collab/drafts")
def drafts_list(req: Request, limit: int = 50, cursor: str | None = None):
    """Geteilte Entwürfe, die mit mir geteilt sind oder die ich geteilt habe."""
    c = ctx(req)
    need(c, "messages.read")
    n = lim(limit)
    where, args = ["d.shared_with <> '{}'", "m.state = 'draft'", "m.mailbox_folder = 'main'",
                   "(m.created_by = %s OR %s = ANY(d.shared_with))"], [c["user_id"], c["user_id"]]
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(m.updated_at, m.message_id) < (%s, %s::uuid)"); args += list(cur_)
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""SELECT m.message_id, m.subject, m.mode, m.version, m.created_by, m.updated_at, m.last_edited_by,
                               d.shared_by, d.shared_at, d.shared_with, d.lock_user, d.lock_expires_at
                          FROM ccm.collab_drafts d JOIN ccm.messages m USING (message_id)
                         WHERE {' AND '.join(where)} ORDER BY m.updated_at DESC, m.message_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        names = _names(cur, c["org_id"], [x for r in rows for x in (r["created_by"], r["shared_by"], r["lock_user"],
                                                                     r["last_edited_by"])])
    now = datetime.now(timezone.utc)
    items = [{"id": str(r["message_id"]), "name": r["subject"] or "",
              "display_name": (_person(names, r["created_by"]) or {}).get("display_name"),
              "user_ids": [str(x) for x in r["shared_with"]],
              "message_id": str(r["message_id"]), "subject": r["subject"], "mode": r["mode"], "version": r["version"],
              "created_by": _person(names, r["created_by"]), "last_edited_by": _person(names, r["last_edited_by"] or r["created_by"]),
              "shared_by": _person(names, r["shared_by"]), "shared_at": r["shared_at"], "updated_at": r["updated_at"],
              "locked_by": _person(names, r["lock_user"]) if r["lock_user"] and r["lock_expires_at"] > now else None}
             for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["message_id"]) if more else None}


@router.get("/api/collab/drafts/{message_id}")
def draft_get(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        m, d = _draft(cur, c, message_id)
        return _draft_out(cur, c, m, d)


@router.put("/api/collab/drafts/{message_id}/share")
def draft_share(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """{user_ids: [...]} = mit genau diesen Mitgliedern teilen (ersetzt die Liste); [] = nicht mehr geteilt."""
    c = ctx(req)
    need(c, "messages.write")
    b = body_json(raw, 5000)
    v = b.get("user_ids")
    if not isinstance(v, list) or len(v) > 50:
        raise Fail(422, "invalid", {"fields": {"user_ids": "required"}})
    ids = sorted({_uuid(x, "user_ids") for x in v})
    with _tx(c["org_id"]) as cur:
        m, d = _draft(cur, c, message_id, lock=True)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        if str(m["created_by"]) != str(c["user_id"]) and c["role"] not in ("owner", "admin"):
            raise Fail(403, "forbidden", {"reason": "not_creator"})
        members = _members(cur, c["org_id"])
        bad = [x for x in ids if x not in members]
        if bad:
            raise Fail(422, "invalid", {"fields": {"user_ids": "not_a_member"}, "invalid_user_ids": bad})
        ids = [x for x in ids if x != str(m["created_by"])]
        old = sorted(str(x) for x in (d.get("shared_with") or []))
        if old != ids:
            cur.execute("""INSERT INTO ccm.collab_drafts(message_id, org_id, shared_with, shared_by, shared_at, updated_at)
                           VALUES (%s,%s,%s::uuid[],%s,now(),now())
                           ON CONFLICT (message_id) DO UPDATE SET shared_with = EXCLUDED.shared_with,
                                  shared_by = EXCLUDED.shared_by, shared_at = EXCLUDED.shared_at, updated_at = now()""",
                        (message_id, c["org_id"], ids, c["user_id"]))
            what = "draft_shared" if ids else "draft_unshared"
            _activity(cur, c, "message", str(message_id), what, {"count": len(ids)})
            audit(cur, c, "collab." + what, "message", str(message_id), {"count": len(ids)}, req)
        m, d = _draft(cur, c, message_id)
        return _draft_out(cur, c, m, d)


@router.post("/api/collab/drafts/{message_id}/lock")
def draft_lock(req: Request, message_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Sperre holen oder verlängern (Lebenszeichen alle 30 s; verfällt nach 2 Minuten). force=true übernimmt eine fremde Sperre."""
    c = ctx(req)
    need(c, "messages.write")
    b = body_json(raw, 1000)
    force = b.get("force") is True
    LIMIT.check(f"collab_lock:{c['user_id']}", 240, 3600)
    with _tx(c["org_id"]) as cur:
        m, d = _draft(cur, c, message_id, lock=True)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        if not _shared_with_me(c, m, d):
            raise Fail(403, "draft_not_shared")
        prev = str(d["lock_user"]) if _lock_active(d) else None
        if prev and prev != str(c["user_id"]) and not force:
            names = _names(cur, c["org_id"], [prev])
            raise Fail(409, "draft_locked", {"lock": {"user": _person(names, prev), "expires_at": d["lock_expires_at"].isoformat()}})
        cur.execute("""INSERT INTO ccm.collab_drafts(message_id, org_id, lock_user, lock_acquired_at, lock_expires_at, updated_at)
                       VALUES (%s,%s,%s,now(),now() + %s,now())
                       ON CONFLICT (message_id) DO UPDATE SET lock_user = EXCLUDED.lock_user,
                              lock_acquired_at = CASE WHEN %s THEN collab_drafts.lock_acquired_at ELSE now() END,
                              lock_expires_at = EXCLUDED.lock_expires_at,
                              updated_at = CASE WHEN %s THEN collab_drafts.updated_at ELSE now() END""",
                    (message_id, c["org_id"], c["user_id"], LOCK_TTL, prev == str(c["user_id"]), prev == str(c["user_id"])))
        if prev and prev != str(c["user_id"]):
            _activity(cur, c, "message", str(message_id), "draft_lock_taken", {"from": prev})
            audit(cur, c, "collab.draft_lock_taken", "message", str(message_id), None, req)
        m, d = _draft(cur, c, message_id)
        return _draft_out(cur, c, m, d)


@router.delete("/api/collab/drafts/{message_id}/lock")
def draft_unlock(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with _tx(c["org_id"]) as cur:
        m, d = _draft(cur, c, message_id)
        cur.execute("""UPDATE ccm.collab_drafts SET lock_user = NULL, lock_acquired_at = NULL, lock_expires_at = NULL,
                              updated_at = now() WHERE message_id = %s AND lock_user = %s""", (message_id, c["user_id"]))
        m, d = _draft(cur, c, message_id)
        return _draft_out(cur, c, m, d)


def draft_edit_guard(cur, c: dict, m: dict):
    """Für PATCH /api/messages/{id} (Patch): fremde Entwürfe nur, wenn mit mir geteilt; fremde aktive Sperre -> 409 draft_locked."""
    cur.execute("SELECT shared_with, lock_user, lock_expires_at FROM ccm.collab_drafts WHERE message_id = %s", (m["message_id"],))
    d = cur.fetchone() or {"shared_with": [], "lock_user": None, "lock_expires_at": None}
    if not _shared_with_me(c, m, d):
        raise Fail(403, "draft_not_shared")
    if _lock_active(d) and str(d["lock_user"]) != str(c["user_id"]):
        names = _names(cur, c["org_id"], [d["lock_user"]])
        raise Fail(409, "draft_locked", {"lock": {"user": _person(names, d["lock_user"]),
                                                  "expires_at": d["lock_expires_at"].isoformat()}})


# =====================================================================================================
# Freigaben
# =====================================================================================================
def approval_rule(cur, c: dict, message_id) -> str | None:
    """Für /schedule (Patch): verlangt dieser Versand eine Freigabe? (geplanter Versand mit Freigabe folgt später)"""
    _q(cur, "SELECT ccm.collab_approval_rule(%s,%s,%s) AS r", (c["org_id"], c["user_id"], str(message_id)))
    return cur.fetchone()["r"]


def approval_gate(cur, c: dict, m: dict, idem: uuid.UUID, conf: dict, accepted: list, fp: bytes, req: Request | None = None):
    """Für /send (Patch), nach bestandener Vorabprüfung. Braucht der Versand eine Freigabe, wird eine Anfrage angelegt
    (gleicher Idempotency-Key = gleiche Anfrage) und die Antwort {status:'approval_pending', approval_id, rule} zurückgegeben;
    sonst None (normaler Versand)."""
    import json
    confirm = {"version": conf["version"], "recipient_count": conf["recipient_count"], "classification": conf["classification"],
               "accept_warnings": sorted(accepted)}
    _q(cur, "SELECT ccm.collab_approval_request(%s,%s,%s,%s,%s,%s,%s) AS r",
       (c["org_id"], c["user_id"], str(m["message_id"]), str(idem), json.dumps(confirm), fp,
        ip_prefix(client_ip(req)) if req else None))
    r = cur.fetchone()["r"]
    if not r.get("required"):
        return None
    return {"status": "approval_pending", "approval_id": str(r["approval_id"]), "rule": r["rule"], "replay": r["replay"],
            "message_id": str(m["message_id"])}


APPROVAL_COLS = ("a.approval_id, a.message_id, a.rule, a.status, a.requested_by, a.requested_at, a.approver_id, a.note, "
                 "a.confirm, a.decided_by, "
                 "a.decided_at, a.decision_comment, a.cancel_reason, a.executed_at, a.result, a.content_hash, a.message_version")


def _approval_out(cur, c: dict, rows: list[dict], is_approver: bool) -> list[dict]:
    if not rows:
        return []
    ids = [str(r["message_id"]) for r in rows]
    cur.execute("""SELECT message_id, subject, mode, classification, state, version, to_addrs, recipient_contact_ids, recipient_tags
                     FROM ccm.messages WHERE message_id = ANY(%s::uuid[])""", (ids,))
    msgs = {str(r["message_id"]): r for r in cur.fetchall()}
    names = _names(cur, c["org_id"], [x for r in rows for x in (r["requested_by"], r["decided_by"], r["approver_id"])])
    out = []
    for r in rows:
        m = msgs.get(str(r["message_id"])) or {}
        valid = None
        if r["status"] == "pending":
            _q(cur, "SELECT ccm.collab_message_hash(%s,%s) AS h", (c["org_id"], str(r["message_id"])))
            h = cur.fetchone()["h"]
            valid = h is not None and bytes(h) == bytes(r["content_hash"])
        out.append({"approval_id": str(r["approval_id"]), "message_id": str(r["message_id"]), "rule": r["rule"],
                    "status": r["status"], "requested_by": _person(names, r["requested_by"]), "requested_at": r["requested_at"],
                    "approver_id": str(r["decided_by"] or r["approver_id"]) if (r["decided_by"] or r["approver_id"]) else None,
                    "requested_approver": _person(names, r["approver_id"]), "note": r["note"],
                    "decided_by": _person(names, r["decided_by"]), "decided_at": r["decided_at"],
                    "decision_comment": r["decision_comment"], "cancel_reason": r["cancel_reason"],
                    "executed_at": r["executed_at"], "result_state": (r["result"] or {}).get("state"),
                    "confirm": {k: r["confirm"].get(k) for k in ("version", "recipient_count", "classification", "accept_warnings")},
                    "message": {"subject": m.get("subject"), "mode": m.get("mode"), "classification": m.get("classification"),
                                "state": m.get("state"), "version": m.get("version")},
                    "still_valid": valid,
                    "can_decide": is_approver and r["status"] == "pending" and str(r["requested_by"]) != str(c["user_id"]),
                    "can_withdraw": r["status"] == "pending" and str(r["requested_by"]) == str(c["user_id"])})
    return out


@router.get("/api/collab/approvals")
def approvals_list(req: Request, scope: str = "to_decide", status: str = "pending", limit: int = 50, cursor: str | None = None):
    """scope: to_decide (Freigebende: fremde Anfragen) | mine (eigene Anfragen) | all (Freigebende und org.audit)."""
    c = ctx(req)
    need(c, "messages.read")
    if scope not in ("to_decide", "mine", "all"):
        raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
    sts = status.split(",") if status and status != "any" else None
    if sts and any(s not in ("pending", "approved", "rejected", "cancelled", "withdrawn") for s in sts):
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with _tx(c["org_id"]) as cur:
        act = _actor(cur, c["org_id"], c["user_id"])
        is_appr = bool(act and act["is_approver"])
        where, args = [], []
        if scope == "to_decide":
            if not is_appr:
                raise Fail(403, "forbidden")
            where.append("a.requested_by <> %s"); args.append(c["user_id"])
        elif scope == "mine":
            where.append("a.requested_by = %s"); args.append(c["user_id"])
        elif not (is_appr or "org.audit" in c["permissions"]):
            raise Fail(403, "forbidden")
        if sts:
            where.append("a.status = ANY(%s)"); args.append(sts)
        if cur_:
            where.append("(a.requested_at, a.approval_id) < (%s, %s::uuid)"); args += list(cur_)
        cur.execute(f"""SELECT {APPROVAL_COLS} FROM ccm.approval_requests a {'WHERE ' + ' AND '.join(where) if where else ''}
                         ORDER BY a.requested_at DESC, a.approval_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        items = _approval_out(cur, c, rows, is_appr)
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["requested_at"], rows[-1]["approval_id"]) if more else None}


@router.post("/api/collab/items/{kind}/{item_id}/approval", status_code=201)
def approval_request(req: Request, kind: str, item_id: str, raw: bytes = Depends(raw_body)):
    """Freigabe für einen Entwurf anfragen: {approver_id?, note?}. Auch ohne Pflichtregel (rule 'requested').
    Vorabprüfung wie /send im Namen der anfragenden Person (Blocker -> 422). Die aktuellen Hinweise gelten als zur Freigabe
    vorgelegt: die freigebende Person sieht sie und bestätigt sie mit der Freigabe. Optional Idempotency-Key (uuid)."""
    import json
    c = ctx(req)
    need(c, "messages.send")
    d = body_json(raw, 10_000)
    errs: dict = {}
    appr = _uuid(d["approver_id"], "approver_id") if d.get("approver_id") is not None else None
    note = _plain(d.get("note"), "note", 2000, errs)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    key = req.headers.get("Idempotency-Key")
    try:
        idem = uuid.UUID(key) if key else uuid.uuid4()
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"Idempotency-Key": "uuid_required"}}) from None
    with _tx(c["org_id"]) as cur:
        item_id = _item_check(cur, c, kind, item_id)
        if kind != "message":
            raise Fail(422, "invalid", {"fields": {"kind": "message_only"}})
        m = _load_msg(cur, item_id)
        if m["state"] != "draft":
            raise Fail(409, "not_a_draft")
        chk = _check(cur, c, m)
        if chk["blockers"]:
            raise Fail(422, "send_blocked", {"blockers": chk["blockers"]})
        accepted = sorted({w["code"] for w in chk["warnings"]})
        conf = {"version": chk["version"], "recipient_count": chk["recipient_count"], "classification": chk["classification"],
                "accept_warnings": accepted}
        fp = fingerprint(item_id, conf["version"], conf["recipient_count"], conf["classification"], accepted)
        _q(cur, "SELECT ccm.collab_approval_request(%s,%s,%s,%s,%s,%s,%s,%s,%s,true) AS r",
           (c["org_id"], c["user_id"], item_id, str(idem), json.dumps(conf), fp, ip_prefix(client_ip(req)), appr, note))
        r = cur.fetchone()["r"]
        a, is_appr = _approval_load(cur, c, r["approval_id"])
        return _approval_out(cur, c, [a], is_appr)[0]


def _approval_load(cur, c: dict, approval_id) -> tuple[dict, bool]:
    need(c, "messages.read")
    cur.execute(f"SELECT {APPROVAL_COLS} FROM ccm.approval_requests a WHERE a.approval_id = %s", (approval_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    act = _actor(cur, c["org_id"], c["user_id"])
    return r, bool(act and act["is_approver"])


@router.get("/api/collab/approvals/{approval_id}")
def approval_get(req: Request, approval_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        r, is_appr = _approval_load(cur, c, approval_id)
        return _approval_out(cur, c, [r], is_appr)[0]


def _decision_comment(raw: bytes, required: bool) -> str | None:
    d = body_json(raw, 10_000)
    errs: dict = {}
    v = _plain(d.get("comment"), "comment", 2000, errs, required)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return v


@router.post("/api/collab/approvals/{approval_id}/approve")
def approval_approve(req: Request, approval_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Freigeben = sofort einreihen (ccm.enqueue_message, Schlüssel und Bestätigung der ursprünglichen Anfrage, im Namen der
    anfragenden Person). Vorher dieselbe Vorabprüfung wie /send für die anfragende Person; Blocker -> 422, Anfrage bleibt offen."""
    c = ctx(req)
    comment = _decision_comment(raw, False)
    stale = False
    with _tx(c["org_id"]) as cur:
        a, is_appr = _approval_load(cur, c, approval_id)
        if not is_appr:
            raise Fail(403, "forbidden")
        if str(a["requested_by"]) == str(c["user_id"]):
            raise Fail(403, "forbidden", {"reason": "own_request"})
        if a["status"] != "pending":
            raise Fail(409, "approval_not_pending", {"status": a["status"]})
        rq = _actor(cur, c["org_id"], a["requested_by"])
        m = _load_msg(cur, a["message_id"])
        if m["state"] == "draft" and m["version"] == a["message_version"]:
            rc = {"org_id": c["org_id"], "user_id": a["requested_by"], "role": rq["role"] if rq else None,
                  "permissions": list(rq["permissions"]) if rq else []}
            chk = _check(cur, rc, m)
            if chk["blockers"]:
                raise Fail(422, "send_blocked", {"blockers": chk["blockers"]})
            open_w = {w["code"] for w in chk["warnings"]} - set(a["confirm"].get("accept_warnings") or [])
            if open_w:
                raise Fail(409, "confirm_mismatch", {"unaccepted_warnings": sorted(open_w)})
        _q(cur, "SELECT ccm.collab_approval_execute(%s,%s,%s,%s,%s) AS r",
           (c["org_id"], c["user_id"], str(approval_id), comment, ip_prefix(client_ip(req))))
        res = cur.fetchone()["r"]
        stale = res.get("status") == "stale"
        if not stale:
            r, _ = _approval_load(cur, c, approval_id)
            out = _approval_out(cur, c, [r], True)[0]
    if stale:
        raise Fail(409, "approval_stale", {"approval_id": str(approval_id), "reason": "edited"})
    return out


@router.post("/api/collab/approvals/{approval_id}/reject")
def approval_reject(req: Request, approval_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    comment = _decision_comment(raw, True)
    with _tx(c["org_id"]) as cur:
        _approval_load(cur, c, approval_id)
        _q(cur, "SELECT ccm.collab_approval_reject(%s,%s,%s,%s,%s) AS r",
           (c["org_id"], c["user_id"], str(approval_id), comment, ip_prefix(client_ip(req))))
        cur.fetchone()
        r, is_appr = _approval_load(cur, c, approval_id)
        return _approval_out(cur, c, [r], is_appr)[0]


@router.post("/api/collab/approvals/{approval_id}/withdraw")
def approval_withdraw(req: Request, approval_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        _approval_load(cur, c, approval_id)
        _q(cur, "SELECT ccm.collab_approval_withdraw(%s,%s,%s,%s) AS r",
           (c["org_id"], c["user_id"], str(approval_id), ip_prefix(client_ip(req))))
        cur.fetchone()
        r, is_appr = _approval_load(cur, c, approval_id)
        return _approval_out(cur, c, [r], is_appr)[0]


# =====================================================================================================
# Änderungen seit … (Polling statt SSE, siehe Vertrag)
# =====================================================================================================
@router.get("/api/collab/changes")
def changes(req: Request, since: str = ""):
    """Leichtgewichtige Abfrage alle ~15 s (poll_after_s). Liefert geänderte Elemente/Entwürfe seit `since` (Wert `cursor` der
    vorigen Antwort; Überlappung 10 s, Einträge können doppelt kommen) und Zähler. Ohne/zu altes since: reset=true."""
    c = ctx(req)
    LIMIT.check(f"collab_changes:{c['user_id']}", 600, 3600)
    reset = False
    t0 = None
    if since:
        try:
            t0 = datetime.fromisoformat(since)
            if t0.tzinfo is None:
                raise ValueError
        except ValueError:
            raise Fail(422, "invalid", {"fields": {"since": "invalid"}}) from None
    with _tx(c["org_id"]) as cur:
        cur.execute("SELECT clock_timestamp() AS now")
        now = cur.fetchone()["now"]
        if t0 is None or t0 < now - timedelta(hours=24) or t0 > now + timedelta(minutes=5):
            reset, t0 = True, now
        frm = t0 - CHANGES_OVERLAP
        items, drafts = [], []
        if not reset:
            cur.execute("""SELECT item_kind, item_id, max(at) AS at, array_agg(DISTINCT kind) AS kinds FROM ccm.collab_activity
                            WHERE at > %s GROUP BY item_kind, item_id ORDER BY max(at) DESC LIMIT 200""", (frm,))
            items = [r for r in cur.fetchall()
                     if (r["item_kind"] != "conversation" or "inbox.read" in c["permissions"])]
            if "messages.read" in c["permissions"]:
                cur.execute("""SELECT m.message_id::text AS message_id, greatest(m.updated_at, d.updated_at) AS at, m.version
                                 FROM ccm.collab_drafts d JOIN ccm.messages m USING (message_id)
                                WHERE (d.updated_at > %s OR m.updated_at > %s) AND (%s = ANY(d.shared_with) OR m.created_by = %s)
                                ORDER BY 2 DESC LIMIT 200""", (frm, frm, c["user_id"], c["user_id"]))
                drafts = cur.fetchall()
        cur.execute("""SELECT count(*) FILTER (WHERE read_at IS NULL) AS unread,
                              count(*) FILTER (WHERE created_at > %s) AS fresh FROM ccm.notifications WHERE user_id = %s""",
                    (frm, c["user_id"]))
        nt = cur.fetchone()
        act = _actor(cur, c["org_id"], c["user_id"])
        pending = None
        if act and act["is_approver"]:
            cur.execute("SELECT count(*) AS n FROM ccm.approval_requests WHERE status = 'pending' AND requested_by <> %s",
                        (c["user_id"],))
            pending = cur.fetchone()["n"]
    return {"cursor": now.isoformat(), "reset": reset, "items": items, "drafts": drafts,
            "notifications_unread": nt["unread"], "new_notifications": nt["fresh"] > 0 and not reset,
            "approvals_to_decide": pending, "poll_after_s": POLL_AFTER_S}


# =====================================================================================================
# Benachrichtigungseinstellungen je Person (ccm.notification_prefs; eine Quelle auch für Webmail)
# =====================================================================================================
def _prefs_out(cur, c: dict) -> dict:
    cur.execute("SELECT * FROM ccm.notification_prefs WHERE user_id = %s", (c["user_id"],))
    r = cur.fetchone() or {"new_mail": True, "mentions": True, "assignments": True, "campaign_done": True, "digest": False,
                           "updated_at": None}
    return {**{k: r[k] for k in PREF_KEYS}, "updated_at": r["updated_at"]}


@router.get("/api/collab/notification-prefs")
def prefs_get(req: Request):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        return _prefs_out(cur, c)


@router.put("/api/collab/notification-prefs")
def prefs_put(req: Request, raw: bytes = Depends(raw_body)):
    """Nur gesendete Felder ändern sich. mentions/assignments wirken sofort auf die Benachrichtigungen dieses Strangs;
    new_mail, campaign_done, digest werden gespeichert (Erzeuger folgen; E-Mail-Zusammenfassung wird noch nicht versendet)."""
    c = ctx(req)
    d = body_json(raw, 2000)
    sets = {k: d[k] for k in PREF_KEYS if k in d}
    bad = {k: "invalid" for k, v in sets.items() if not isinstance(v, bool)}
    if bad or not sets:
        raise Fail(422, "invalid", {"fields": bad or {"body": "required"}})
    cols = list(sets)
    with _tx(c["org_id"]) as cur:
        cur.execute(f"""INSERT INTO ccm.notification_prefs(org_id, user_id, {', '.join(cols)})
                        VALUES (%s,%s,{', '.join(['%s'] * len(cols))})
                        ON CONFLICT (org_id, user_id) DO UPDATE SET {', '.join(f'{k} = EXCLUDED.{k}' for k in cols)},
                               updated_at = now()""",
                    [c["org_id"], c["user_id"]] + [sets[k] for k in cols])
        return _prefs_out(cur, c)
