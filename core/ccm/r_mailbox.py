"""Strang Postfach: Papierkorb, eigene Ordner mit Zählern, Weiterleiten und Allen antworten, Signaturen, Vorlagen, Suche,
Sammelaktionen. Vertrag: api/fragments/mailbox.yaml. Alle Pfade unter /api/mailbox (keine Kollision mit /api/conversations/{id}).

Regeln wie in app.py: Mandant nur aus der Sitzung, Daten nur in db.tenant() (RLS), Endgültiges Löschen nur über
ccm.mailbox_delete (SECURITY DEFINER, prüft das Recht `mailbox.delete` erneut). Ins Protokoll nur IDs und Zahlen."""
from __future__ import annotations

import html
import json
import re
import uuid

from fastapi import Depends, APIRouter, Request, Response

from . import content as C
from . import db
from .app import (raw_body, ALLOWED_EXT, CONV_COLS, MAGIC, MSG_COLS, LIMIT, Fail, _inbox_on, _msg_out, audit, body_json, client_ip,
                  ctx, dec_cursor, enc_cursor, lim, need)
from .security import ip_prefix

router = APIRouter()

SYSTEM_FOLDERS = ("inbox", "archive", "spam", "trash")
MSG_FOLDERS = {"drafts": ("draft",), "outbox": ("queued", "sending"), "sent": ("sent", "partially_failed"),
               "failed": ("failed", "cancelled")}
TRASHABLE_STATES = ("draft", "sent", "partially_failed", "failed", "cancelled")
BULK_MAX = 200
MAX_FOLDERS = 50
MAX_SIGNATURES = 20
SIGNATURE_MAX = 5000
CONV_OUT = CONV_COLS + ", custom_folder_id, trashed_at"
TPL_COLS = "template_id, kind, scope, owner_user_id, name, subject, body_html, created_by, created_at, updated_at"
SIG_COLS = "signature_id, user_id, name, body_html, is_default, created_at, updated_at"
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------- Hilfen
def _uuid(v, field: str) -> str:
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _like(q: str) -> str:
    """ILIKE-Muster mit maskierten Sonderzeichen (\\ % _): Eingaben wirken nur als Text."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _inbox_enabled(cur, org_id: str) -> bool:
    cur.execute("SELECT inbox_enabled FROM ccm.orgs WHERE org_id = %s", (org_id,))
    r = cur.fetchone()
    return bool(r and r["inbox_enabled"])


def _page(rows: list[dict], n: int, at_key: str, id_key: str) -> tuple[list[dict], str | None]:
    more = len(rows) > n
    rows = rows[:n]
    return rows, (enc_cursor(rows[-1][at_key], rows[-1][id_key]) if more else None)


def _text(d: dict, field: str, lo: int, hi: int, errs: dict, required: bool) -> str | None:
    if field not in d:
        if required:
            errs[field] = "required"
        return None
    v = d[field]
    if not isinstance(v, str) or "\r" in v or "\n" in v or not lo <= len(v.strip()) <= hi:
        errs[field] = "invalid"
        return None
    return v.strip()


def _msg_folder(state: str, mailbox_folder: str) -> str:
    if mailbox_folder == "trash":
        return "trash"
    return next((k for k, v in MSG_FOLDERS.items() if state in v), "sent")


# ---------------------------------------------------------------- Funktionen (Ersatz für features in /api/me, siehe Brief)
@router.get("/api/mailbox/features")
def mailbox_features(req: Request):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        inbox = _inbox_enabled(cur, c["org_id"])

    def f(ok: bool, reason: str | None = None):
        return {"enabled": ok, "reason": None if ok else reason}
    return {"trash": f(True), "custom_folders": f(inbox, "not_available_yet"), "counters": f(True),
            "reply_all": f(inbox, "not_available_yet"), "forward": f(True), "signatures": f(True), "templates": f(True),
            "search": f(True), "bulk_actions": f(inbox, "not_available_yet"), "trash_retention_days": 30}


# ---------------------------------------------------------------- Zähler für die Seitenleiste
@router.get("/api/mailbox/counters")
def mailbox_counters(req: Request):
    c = ctx(req)
    out: dict = {"folders": None, "custom": [], "messages": None}
    with db.tenant(c["org_id"]) as cur:
        if "inbox.read" in c["permissions"] and _inbox_enabled(cur, c["org_id"]):
            cur.execute("""SELECT folder, count(*) AS total, count(*) FILTER (WHERE unread) AS unread
                             FROM ccm.conversations GROUP BY folder""")
            by = {r["folder"]: r for r in cur.fetchall()}
            out["folders"] = {f: {"total": by[f]["total"] if f in by else 0, "unread": by[f]["unread"] if f in by else 0}
                              for f in SYSTEM_FOLDERS}
            cur.execute("""SELECT f.folder_id, count(c.conversation_id) AS total, count(c.conversation_id) FILTER (WHERE c.unread) AS unread
                             FROM ccm.mail_folders f LEFT JOIN ccm.conversations c
                               ON c.custom_folder_id = f.folder_id AND c.folder IN ('inbox','archive')
                            GROUP BY f.folder_id, f.position, f.name ORDER BY f.position, lower(f.name)""")
            out["custom"] = cur.fetchall()
        if "messages.read" in c["permissions"]:
            cur.execute("""SELECT count(*) FILTER (WHERE mailbox_folder = 'main' AND state = 'draft') AS drafts,
                                  count(*) FILTER (WHERE state IN ('queued','sending')) AS outbox,
                                  count(*) FILTER (WHERE mailbox_folder = 'main' AND state IN ('failed','cancelled')) AS failed,
                                  count(*) FILTER (WHERE mailbox_folder = 'trash') AS trash
                             FROM ccm.messages""")
            out["messages"] = cur.fetchone()
    trash = (out["folders"]["trash"]["total"] if out["folders"] else 0) + (out["messages"]["trash"] if out["messages"] else 0)
    out["trash_total"] = trash
    return out


# ---------------------------------------------------------------- Eigene Ordner
def _folder_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    name = _text(d, "name", 1, 60, errs, not partial)
    if name is not None:
        if "<" in name or ">" in name:
            errs["name"] = "invalid"
        out["name"] = name
    if "color" in d:
        if d["color"] is not None and (not isinstance(d["color"], str) or not _COLOR.match(d["color"])):
            errs["color"] = "invalid"
        out["color"] = d["color"]
    if "position" in d:
        if not isinstance(d["position"], int) or isinstance(d["position"], bool) or not 0 <= d["position"] <= 1000:
            errs["position"] = "invalid"
        out["position"] = d["position"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


FOLDER_COLS = "folder_id, name, color, position, created_at, updated_at"


@router.get("/api/mailbox/folders")
def folders_list(req: Request):
    c = ctx(req)
    need(c, "inbox.read")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute(f"SELECT {FOLDER_COLS} FROM ccm.mail_folders ORDER BY position, lower(name)")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/mailbox/folders", status_code=201)
def folders_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "inbox.write")
    d = _folder_input(body_json(raw, 2000), partial=False)
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute("SELECT count(*) AS n FROM ccm.mail_folders")
        if cur.fetchone()["n"] >= MAX_FOLDERS:
            raise Fail(409, "too_many_folders", {"max": MAX_FOLDERS})
        cur.execute("SELECT 1 FROM ccm.mail_folders WHERE lower(btrim(name)) = lower(%s)", (d["name"],))
        if cur.fetchone():
            raise Fail(409, "folder_exists")
        cols = ["org_id", "created_by"] + list(d)
        cur.execute(f"INSERT INTO ccm.mail_folders({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {FOLDER_COLS}",
                    [c["org_id"], c["user_id"]] + list(d.values()))
        r = cur.fetchone()
        audit(cur, c, "mailbox.folder_created", "mail_folder", str(r["folder_id"]), None, req)
    return r


@router.patch("/api/mailbox/folders/{folder_id}")
def folders_patch(req: Request, folder_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "inbox.write")
    d = _folder_input(body_json(raw, 2000), partial=True)
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute(f"SELECT {FOLDER_COLS} FROM ccm.mail_folders WHERE folder_id = %s FOR UPDATE", (folder_id,))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        if not d:
            return r
        if "name" in d:
            cur.execute("SELECT 1 FROM ccm.mail_folders WHERE lower(btrim(name)) = lower(%s) AND folder_id <> %s", (d["name"], folder_id))
            if cur.fetchone():
                raise Fail(409, "folder_exists")
        cur.execute(f"UPDATE ccm.mail_folders SET {', '.join(f'{k} = %s' for k in d)}, updated_at = now() WHERE folder_id = %s "
                    f"RETURNING {FOLDER_COLS}", list(d.values()) + [folder_id])
        r = cur.fetchone()
        audit(cur, c, "mailbox.folder_updated", "mail_folder", str(folder_id), {"fields": sorted(d)}, req)
    return r


@router.delete("/api/mailbox/folders/{folder_id}", status_code=204)
def folders_delete(req: Request, folder_id: uuid.UUID):
    """Ordner löschen: Unterhaltungen bleiben in ihrem Systemordner, nur die Zuordnung entfällt."""
    c = ctx(req)
    need(c, "inbox.write")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        cur.execute("DELETE FROM ccm.mail_folders WHERE folder_id = %s RETURNING folder_id", (folder_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "mailbox.folder_deleted", "mail_folder", str(folder_id), None, req)
    return Response(status_code=204)


# ---------------------------------------------------------------- Unterhaltungen: Liste, Papierkorb, Ordner, Sammelaktionen
@router.get("/api/mailbox/conversations")
def conversations_list(req: Request, folder: str = "inbox", custom_folder_id: str | None = None, unread: bool | None = None,
                       limit: int = 50, cursor: str | None = None):
    """Wie /api/conversations, zusätzlich Ordner `trash` und eigene Ordner (`custom_folder_id`, dann ohne Papierkorb/Spam)."""
    c = ctx(req)
    need(c, "inbox.read")
    where, args = [], []
    order_col = "last_message_at"
    if custom_folder_id:
        where += ["custom_folder_id = %s", "folder IN ('inbox','archive')"]
        args.append(_uuid(custom_folder_id, "custom_folder_id"))
    else:
        if folder not in SYSTEM_FOLDERS:
            raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
        where.append("folder = %s"); args.append(folder)
    if unread is not None:
        where.append("unread = %s"); args.append(unread)
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append(f"({order_col}, conversation_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        if custom_folder_id:
            cur.execute("SELECT 1 FROM ccm.mail_folders WHERE folder_id = %s", (args[0],))
            if not cur.fetchone():
                raise Fail(404, "not_found")
        cur.execute(f"SELECT {CONV_OUT} FROM ccm.conversations WHERE {' AND '.join(where)} "
                    f"ORDER BY {order_col} DESC, conversation_id DESC LIMIT %s", args + [n + 1])
        rows, nxt = _page(cur.fetchall(), n, order_col, "conversation_id")
    return {"items": rows, "next_cursor": nxt}


def _conv_update(cur, cid, sets: dict, extra_where: str = "") -> dict | None:
    assign = ", ".join(f"{k} = {v}" for k, v in sets.items())
    cur.execute(f"UPDATE ccm.conversations SET {assign} WHERE conversation_id = %s{extra_where} RETURNING {CONV_OUT}", (cid,))
    return cur.fetchone()


def _conv_exists(cur, cid) -> dict:
    cur.execute("SELECT conversation_id, folder FROM ccm.conversations WHERE conversation_id = %s FOR UPDATE", (cid,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.post("/api/mailbox/conversations/{conversation_id}/trash")
def conversation_trash(req: Request, conversation_id: uuid.UUID):
    c = ctx(req)
    need(c, "inbox.write")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        _conv_exists(cur, conversation_id)
        row = _conv_update(cur, conversation_id, {"folder": "'trash'"})
        audit(cur, c, "conversation.trashed", "conversation", str(conversation_id), None, req)
    return row


@router.post("/api/mailbox/conversations/{conversation_id}/restore")
def conversation_restore(req: Request, conversation_id: uuid.UUID):
    c = ctx(req)
    need(c, "inbox.write")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        if _conv_exists(cur, conversation_id)["folder"] != "trash":
            raise Fail(409, "not_in_trash")
        row = _conv_update(cur, conversation_id, {"folder": "coalesce(restore_folder, 'inbox')"})
        audit(cur, c, "conversation.restored", "conversation", str(conversation_id), None, req)
    return row


@router.put("/api/mailbox/conversations/{conversation_id}/custom-folder")
def conversation_custom_folder(req: Request, conversation_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Eigenen Ordner zuordnen (`custom_folder_id`) oder entfernen (null). `archive: true` nimmt sie aus dem Posteingang."""
    c = ctx(req)
    need(c, "inbox.write")
    d = body_json(raw, 1000)
    if "custom_folder_id" not in d:
        raise Fail(422, "invalid", {"fields": {"custom_folder_id": "required"}})
    fid = _uuid(d["custom_folder_id"], "custom_folder_id") if d["custom_folder_id"] is not None else None
    archive = d.get("archive", False)
    if not isinstance(archive, bool):
        raise Fail(422, "invalid", {"fields": {"archive": "invalid"}})
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        conv = _conv_exists(cur, conversation_id)
        if fid:
            cur.execute("SELECT 1 FROM ccm.mail_folders WHERE folder_id = %s", (fid,))
            if not cur.fetchone():
                raise Fail(404, "not_found")
        cur.execute("UPDATE ccm.conversations SET custom_folder_id = %s WHERE conversation_id = %s", (fid, conversation_id))
        sets = {"folder": "'archive'"} if archive and fid and conv["folder"] == "inbox" else {"folder": "folder"}
        row = _conv_update(cur, conversation_id, sets)
        audit(cur, c, "conversation.custom_folder", "conversation", str(conversation_id), {"custom_folder_id": fid}, req)
    return row


@router.delete("/api/mailbox/conversations/{conversation_id}", status_code=204)
def conversation_delete(req: Request, conversation_id: uuid.UUID):
    c = ctx(req)
    need(c, "inbox.write")
    need(c, "mailbox.delete")
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        _conv_exists(cur, conversation_id)
        _delete(cur, c, "conversation", conversation_id, req)
    return Response(status_code=204)


def _delete(cur, c: dict, kind: str, id_, req: Request):
    cur.execute("SELECT ccm.mailbox_delete(%s,%s,%s,%s,%s) AS r",
                (c["org_id"], c["user_id"], kind, id_, ip_prefix(client_ip(req))))
    r = cur.fetchone()["r"]
    if r == "not_in_trash":
        raise Fail(409, "not_in_trash")
    if r == "in_use":
        raise Fail(409, "in_use")
    if r == "too_recent":
        # Versand < 7 Tage: Zustellereignisse/Beschwerden können noch eintreffen (Sperrliste, Notbremse)
        raise Fail(409, "too_recent")


BULK_ACTIONS = {"mark_read", "mark_unread", "move", "trash", "restore", "set_custom_folder"}


@router.post("/api/mailbox/conversations/bulk")
def conversations_bulk(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "inbox.write")
    d = body_json(raw, 20000)
    ids, action = d.get("ids"), d.get("action")
    if not isinstance(ids, list) or not ids or len(ids) > BULK_MAX:
        raise Fail(422, "invalid", {"fields": {"ids": "invalid"}, "max": BULK_MAX})
    if action not in BULK_ACTIONS:
        raise Fail(422, "invalid", {"fields": {"action": "invalid"}})
    ids = list(dict.fromkeys(_uuid(x, "ids") for x in ids))
    extra, args_extra = "", []
    if action == "mark_read":
        assign = "unread = false"
    elif action == "mark_unread":
        assign = "unread = true"
    elif action == "trash":
        assign = "folder = 'trash'"
    elif action == "restore":
        assign, extra = "folder = coalesce(restore_folder, 'inbox')", " AND folder = 'trash'"
    elif action == "move":
        if d.get("folder") not in ("inbox", "archive", "spam"):
            raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
        assign, args_extra = "folder = %s", [d["folder"]]
    else:
        fid = d.get("custom_folder_id")
        fid = _uuid(fid, "custom_folder_id") if fid is not None else None
        assign, args_extra = "custom_folder_id = %s", [fid]
    with db.tenant(c["org_id"]) as cur:
        _inbox_on(cur, c["org_id"])
        if action == "set_custom_folder" and args_extra[0]:
            cur.execute("SELECT 1 FROM ccm.mail_folders WHERE folder_id = %s", (args_extra[0],))
            if not cur.fetchone():
                raise Fail(404, "not_found")
        cur.execute(f"UPDATE ccm.conversations SET {assign} WHERE conversation_id = ANY(%s::uuid[]){extra} RETURNING conversation_id",
                    args_extra + [ids])
        done = {str(r["conversation_id"]) for r in cur.fetchall()}
        audit(cur, c, "conversation.bulk", "conversation", None, {"action": action, "count": len(done)}, req)
    return {"updated": len(done), "skipped": [i for i in ids if i not in done]}


# ---------------------------------------------------------------- Nachrichten (Entwürfe/Gesendete): Liste mit Papierkorb
@router.get("/api/mailbox/messages")
def messages_list(req: Request, folder: str = "sent", limit: int = 50, cursor: str | None = None):
    """Wie /api/messages, aber ohne Nachrichten im Papierkorb; `folder=trash` listet den Papierkorb."""
    c = ctx(req)
    need(c, "messages.read")
    if folder == "trash":
        where, args, order_col = ["mailbox_folder = 'trash'"], [], "trashed_at"
    elif folder in MSG_FOLDERS:
        where, args, order_col = ["mailbox_folder = 'main'", "state = ANY(%s)"], [list(MSG_FOLDERS[folder])], "updated_at"
    else:
        raise Fail(422, "invalid", {"fields": {"folder": "invalid"}})
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append(f"({order_col}, message_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT message_id, mode, classification, state, subject, to_addrs, recipient_contact_ids, updated_at,
                               trashed_at, mailbox_folder,
                               (SELECT count(*) FROM ccm.message_attachments ma WHERE ma.message_id = m.message_id) AS attachments
                          FROM ccm.messages m WHERE {' AND '.join(where)}
                         ORDER BY {order_col} DESC, message_id DESC LIMIT %s""", args + [n + 1])
        rows, nxt = _page(cur.fetchall(), n, order_col, "message_id")
    return {"items": [_msg_item(r) for r in rows], "next_cursor": nxt}


def _recipient_summary(r: dict) -> str:
    if r["mode"] == "conversation":
        names = [a.get("name") or a.get("email", "") for a in r["to_addrs"]]
        return ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    return f"{len(r['recipient_contact_ids'])} contacts"


def _msg_item(r: dict) -> dict:
    return {"message_id": r["message_id"], "mode": r["mode"], "classification": r["classification"], "state": r["state"],
            "subject": r["subject"], "recipient_summary": _recipient_summary(r), "has_attachments": r["attachments"] > 0,
            "folder": _msg_folder(r["state"], r["mailbox_folder"]), "updated_at": r["updated_at"], "trashed_at": r["trashed_at"]}


def _msg_row(cur, mid, lock: bool = True) -> dict:
    cur.execute(f"SELECT message_id, state, mailbox_folder FROM ccm.messages WHERE message_id = %s AND mailbox_folder <> 'deleted'"
                f"{' FOR UPDATE' if lock else ''}", (mid,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.post("/api/mailbox/messages/{message_id}/trash")
def message_trash(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with db.tenant(c["org_id"]) as cur:
        m = _msg_row(cur, message_id)
        if m["state"] not in TRASHABLE_STATES:
            raise Fail(409, "message_in_progress")
        if m["mailbox_folder"] != "trash":
            cur.execute("UPDATE ccm.messages SET mailbox_folder = 'trash', trashed_at = now() WHERE message_id = %s", (message_id,))
            audit(cur, c, "message.trashed", "message", str(message_id), None, req)
        return _msg_out(cur, _load(cur, message_id))


@router.post("/api/mailbox/messages/{message_id}/restore")
def message_restore(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    with db.tenant(c["org_id"]) as cur:
        if _msg_row(cur, message_id)["mailbox_folder"] != "trash":
            raise Fail(409, "not_in_trash")
        cur.execute("UPDATE ccm.messages SET mailbox_folder = 'main', trashed_at = NULL WHERE message_id = %s", (message_id,))
        audit(cur, c, "message.restored", "message", str(message_id), None, req)
        return _msg_out(cur, _load(cur, message_id))


@router.delete("/api/mailbox/messages/{message_id}", status_code=204)
def message_delete(req: Request, message_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.write")
    need(c, "mailbox.delete")
    with db.tenant(c["org_id"]) as cur:
        _msg_row(cur, message_id)
        _delete(cur, c, "message", message_id, req)
    return Response(status_code=204)


@router.post("/api/mailbox/trash/empty")
def trash_empty(req: Request):
    """Papierkorb leeren (je Aufruf höchstens 200 Einträge; `remaining` > 0 → erneut aufrufen)."""
    c = ctx(req)
    need(c, "mailbox.delete")
    deleted = in_use = too_recent = 0
    with db.tenant(c["org_id"]) as cur:
        items: list[tuple[str, str]] = []
        if "messages.write" in c["permissions"]:
            # zu frisch versandte Nachrichten (< 7 Tage) zuletzt, damit sie die übrigen nicht blockieren
            cur.execute("""SELECT message_id AS id FROM ccm.messages WHERE mailbox_folder = 'trash'
                            ORDER BY NOT EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.message_id = messages.message_id
                                                    AND coalesce(j.sent_at, j.first_attempt_at) > now() - interval '7 days') DESC,
                                     trashed_at LIMIT %s""", (BULK_MAX,))
            items += [("message", r["id"]) for r in cur.fetchall()]
        if "inbox.write" in c["permissions"] and _inbox_enabled(cur, c["org_id"]):
            cur.execute("SELECT conversation_id AS id FROM ccm.conversations WHERE folder = 'trash' ORDER BY trashed_at LIMIT %s",
                        (BULK_MAX,))
            items += [("conversation", r["id"]) for r in cur.fetchall()]
        items = items[:BULK_MAX]
        for kind, id_ in items:
            cur.execute("SELECT ccm.mailbox_delete(%s,%s,%s,%s,%s) AS r",
                        (c["org_id"], c["user_id"], kind, id_, ip_prefix(client_ip(req))))
            r = cur.fetchone()["r"]
            deleted += r == "deleted"
            in_use += r == "in_use"
            too_recent += r == "too_recent"
        # remaining: was ein erneuter Aufruf noch löschen könnte (ohne zu frisch versandte Nachrichten)
        cur.execute("""SELECT (SELECT count(*) FROM ccm.messages m WHERE m.mailbox_folder = 'trash'
                                 AND NOT EXISTS (SELECT 1 FROM ccm.send_jobs j WHERE j.message_id = m.message_id
                                                    AND coalesce(j.sent_at, j.first_attempt_at) > now() - interval '7 days'))
                            + (SELECT count(*) FROM ccm.conversations WHERE folder = 'trash') AS n""")
        remaining = cur.fetchone()["n"]
    return {"deleted": deleted, "in_use": in_use, "too_recent": too_recent, "remaining": remaining}


def _load(cur, message_id) -> dict:
    cur.execute(f"SELECT {MSG_COLS} FROM ccm.messages WHERE message_id = %s AND mailbox_folder <> 'deleted'", (message_id,))
    m = cur.fetchone()
    if not m:
        raise Fail(404, "not_found")
    return m


# ---------------------------------------------------------------- Antworten, Allen antworten, Weiterleiten
REPLY_MODES = ("reply", "reply_all", "forward")


def _own_addresses(cur) -> set[str]:
    cur.execute("SELECT from_email, reply_to FROM ccm.sender_identities")
    own = set()
    for r in cur.fetchall():
        own |= {x.lower() for x in (r["from_email"], r["reply_to"]) if x}
    return own


def _inbound_source(cur, conversation_id: str | None, inbound_id: str | None) -> dict:
    cols = ("i.inbound_id, i.conversation_id, i.from_email, i.from_name, i.to_addrs, i.cc_addrs, i.subject, i.message_id_hdr, "
            "i.references_hdr, i.body_html, i.body_text, i.received_at")
    if inbound_id:
        cur.execute(f"SELECT {cols} FROM ccm.inbound_messages i WHERE i.inbound_id = %s AND i.fetch_status = 'fetched'", (inbound_id,))
    else:
        cur.execute(f"""SELECT {cols} FROM ccm.inbound_messages i WHERE i.conversation_id = %s AND i.fetch_status = 'fetched'
                         ORDER BY i.received_at DESC LIMIT 1""", (conversation_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _reply(cur, c: dict, src: dict, mode: str) -> dict:
    """Antwortentwurf an den Absender; bei reply_all zusätzlich alle anderen Beteiligten (To/Cc) als Cc, ohne eigene Adressen."""
    if not C.valid_email(src["from_email"]):
        raise Fail(404, "not_found")
    ids = C.msgids(" ".join(x for x in (src["references_hdr"], src["message_id_hdr"]) if x))
    refs = " ".join(ids[-8:]) or None
    irt = src["message_id_hdr"] if src["message_id_hdr"] and C.msgids(src["message_id_hdr"]) == [src["message_id_hdr"]] else None
    to = [{"email": src["from_email"], "name": src["from_name"], "contact_id": None}]
    cc: list[dict] = []
    if mode == "reply_all":
        cur.execute("SELECT max_conversation_recipients AS m FROM ccm.org_limits")
        row = cur.fetchone()
        cap = (row["m"] if row else 50) - 1
        skip = _own_addresses(cur) | {src["from_email"].lower()}
        for a in list(src["to_addrs"] or []) + list(src["cc_addrs"] or []):
            e = str(a.get("email") or "").strip()
            if C.valid_email(e) and e.lower() not in skip and len(cc) < cap:
                skip.add(e.lower())
                name = a.get("name") if isinstance(a.get("name"), str) and "\r" not in a["name"] and "\n" not in a["name"] else None
                cc.append({"email": e, "name": (name or "")[:120] or None, "contact_id": None})
    cur.execute(f"""INSERT INTO ccm.messages(org_id, created_by, mode, subject, to_addrs, cc_addrs, conversation_id, in_reply_to,
                                             references_hdr)
                    VALUES (%s,%s,'conversation',%s,%s,%s,%s,%s,%s) RETURNING {MSG_COLS}""",
                (c["org_id"], c["user_id"], C.reply_subject(src["subject"]), json.dumps(to), json.dumps(cc), src["conversation_id"],
                 irt, refs))
    return cur.fetchone()


def forward_subject(s: str) -> str:
    base = C._SUBJ_PREFIX.sub("", s or "").strip()
    return ("Fwd: " + base)[:250]


def _addr_text(lst) -> str:
    return ", ".join((f"{a.get('name')} <{a.get('email')}>" if a.get("name") else str(a.get("email") or "")) for a in (lst or []))


def forward_body(header: list[tuple[str, str]], body_html: str | None, body_text: str | None) -> str:
    """Zitierter Originalinhalt, bereinigt mit content.clean_html (keine Bilder, Tabellen, Skripte, Stile)."""
    head = "<br>".join(f"{html.escape(k)}: {html.escape(v)}" for k, v in header if v)
    intro = f"<p><br></p><p>---------- Forwarded message ----------<br>{head}</p>"
    if body_html:
        out = C.clean_html(f"{intro}<blockquote>{body_html}</blockquote>")
        if len(out) <= 200_000:
            return out
    text = html.escape((body_text or C.html_to_text(body_html or ""))[:150_000]).replace("\n", "<br>")
    return C.clean_html(f"{intro}<blockquote>{text}</blockquote>")


def _policy_allows(cur, org_id: str, ext: str) -> bool:
    """Anhangsrichtlinie der Organisation (block_risky, 170_saas) wie beim Hochladen – auch für Weiterleiten/Antworten."""
    cur.execute("SELECT ccm.attachment_ext_allowed(%s,%s) AS ok", (org_id, ext))
    return bool(cur.fetchone()["ok"])


def _copy_inbound_attachments(cur, c: dict, inbound_id) -> tuple[list[str], list[dict]]:
    """Eingehende Anhänge als neue ausgehende Kopie (nur sauber geprüft, nur erlaubte Dateitypen wie beim Hochladen)."""
    cur.execute("""SELECT a.attachment_id, a.filename, a.scan_status, substring(a.data from 1 for 16) AS head
                     FROM ccm.inbound_attachments ia JOIN ccm.attachments a USING (attachment_id)
                    WHERE ia.inbound_id = %s ORDER BY ia.position""", (inbound_id,))
    ids, skipped = [], []
    for a in cur.fetchall():
        ext = a["filename"].rsplit(".", 1)[-1].lower() if "." in a["filename"] else ""
        head = bytes(a["head"] or b"")
        reason = None
        if a["scan_status"] != "clean":
            reason = "attachment_not_clean"
        elif ext not in ALLOWED_EXT or (ext in MAGIC and not any(head.startswith(m) for m in MAGIC[ext])) \
                or (ext == "webp" and head[8:12] != b"WEBP"):
            reason = "file_type_not_allowed"
        elif not _policy_allows(cur, c["org_id"], ext):
            reason = "file_type_blocked_by_policy"
        elif len(ids) >= 10:
            reason = "too_many_attachments"
        if reason:
            skipped.append({"attachment_id": a["attachment_id"], "filename": a["filename"], "reason": reason})
            continue
        cur.execute("SELECT ccm.mailbox_copy_attachment(%s,%s,%s,%s) AS id", (c["org_id"], c["user_id"], a["attachment_id"], ALLOWED_EXT[ext]))
        nid = cur.fetchone()["id"]
        if nid:
            ids.append(nid)
        else:
            skipped.append({"attachment_id": a["attachment_id"], "filename": a["filename"], "reason": "attachment_not_clean"})
    return ids, skipped


def _forward(cur, c: dict, d: dict) -> tuple[dict, list[dict]]:
    if d.get("message_id"):
        mid = _uuid(d["message_id"], "message_id")
        cur.execute("""SELECT m.message_id, m.state, m.subject, m.body_html, m.to_addrs, m.cc_addrs, coalesce(m.queued_at, m.updated_at) AS at,
                              s.from_name, s.from_email
                         FROM ccm.messages m LEFT JOIN ccm.sender_identities s USING (sender_id)
                        WHERE m.message_id = %s AND m.mailbox_folder <> 'deleted'""", (mid,))
        src = cur.fetchone()
        if not src:
            raise Fail(404, "not_found")
        if src["state"] == "draft":
            raise Fail(409, "not_sent")
        frm = f"{src['from_name']} <{src['from_email']}>" if src["from_email"] else ""
        header = [("From", frm), ("Date", src["at"].isoformat()), ("Subject", src["subject"]), ("To", _addr_text(src["to_addrs"])),
                  ("Cc", _addr_text(src["cc_addrs"]))]
        body = forward_body(header, src["body_html"], None)
        # Gesendete Anhänge sind schon ausgehend und sauber: gleiche Datei verknüpfen, keine Kopie
        cur.execute("""SELECT a.attachment_id, a.filename FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
                        WHERE ma.message_id = %s AND a.direction = 'out' AND a.scan_status = 'clean' ORDER BY ma.position LIMIT 10""", (mid,))
        att_ids, skipped = [], []
        for r in cur.fetchall():    # Strang Härtung: Richtlinie block_risky gilt auch beim Weiterleiten gesendeter Anhänge
            ext = r["filename"].rsplit(".", 1)[-1].lower() if "." in r["filename"] else ""
            if _policy_allows(cur, c["org_id"], ext):
                att_ids.append(r["attachment_id"])
            else:
                skipped.append({"attachment_id": r["attachment_id"], "filename": r["filename"], "reason": "file_type_blocked_by_policy"})
    else:
        if not d.get("inbound_id") and not d.get("conversation_id"):
            raise Fail(422, "invalid", {"fields": {"inbound_id": "required"}})
        need(c, "inbox.read")
        _inbox_on(cur, c["org_id"])
        src = _inbound_source(cur, _uuid(d["conversation_id"], "conversation_id") if d.get("conversation_id") else None,
                              _uuid(d["inbound_id"], "inbound_id") if d.get("inbound_id") else None)
        frm = f"{src['from_name']} <{src['from_email']}>" if src["from_name"] else src["from_email"]
        header = [("From", frm), ("Date", src["received_at"].isoformat()), ("Subject", src["subject"]),
                  ("To", _addr_text(src["to_addrs"])), ("Cc", _addr_text(src["cc_addrs"]))]
        body = forward_body(header, src["body_html"], src["body_text"])
        att_ids, skipped = _copy_inbound_attachments(cur, c, src["inbound_id"])
    cur.execute(f"""INSERT INTO ccm.messages(org_id, created_by, mode, subject, body_html)
                    VALUES (%s,%s,'conversation',%s,%s) RETURNING {MSG_COLS}""",
                (c["org_id"], c["user_id"], forward_subject(src["subject"]), body))
    m = cur.fetchone()
    for i, a in enumerate(att_ids):
        cur.execute("INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                    (c["org_id"], m["message_id"], a, i))
    return m, skipped


@router.post("/api/mailbox/drafts", status_code=201)
def drafts_create(req: Request, raw: bytes = Depends(raw_body)):
    """Vorbefüllter Entwurf: reply | reply_all (Quelle conversation_id oder inbound_id) | forward (inbound_id, conversation_id
    oder message_id einer gesendeten Nachricht). Klassifizierung bleibt leer; es gelten die normalen Versandregeln."""
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw, 2000)
    mode = d.get("reply_mode")
    if mode not in REPLY_MODES:
        raise Fail(422, "invalid", {"fields": {"reply_mode": "invalid"}})
    LIMIT.check(f"draft:{c['user_id']}", 200, 3600)
    with db.tenant(c["org_id"]) as cur:
        skipped: list[dict] = []
        if mode == "forward":
            m, skipped = _forward(cur, c, d)
            audit(cur, c, "message.forward_draft", "message", str(m["message_id"]),
                  {"source": "message" if d.get("message_id") else "inbound", "attachments_skipped": len(skipped)}, req)
        else:
            need(c, "inbox.write")
            _inbox_on(cur, c["org_id"])
            if not d.get("conversation_id") and not d.get("inbound_id"):
                raise Fail(422, "invalid", {"fields": {"conversation_id": "required"}})
            src = _inbound_source(cur, _uuid(d["conversation_id"], "conversation_id") if d.get("conversation_id") else None,
                                  _uuid(d["inbound_id"], "inbound_id") if d.get("inbound_id") else None)
            m = _reply(cur, c, src, mode)
        out = _msg_out(cur, m)
    out["reply_mode"] = mode
    out["skipped_attachments"] = skipped
    return out


# ---------------------------------------------------------------- Signaturen
def _sig_out(r: dict) -> dict:
    return {"signature_id": r["signature_id"], "scope": "org" if r["user_id"] is None else "personal", "name": r["name"],
            "body_html": r["body_html"], "is_default": r["is_default"], "created_at": r["created_at"], "updated_at": r["updated_at"]}


def _sig_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    name = _text(d, "name", 1, 80, errs, not partial)
    if name is not None:
        out["name"] = name
    if "body_html" in d or not partial:
        raw = d.get("body_html")
        if not isinstance(raw, str) or len(raw) > SIGNATURE_MAX * 4:
            errs["body_html"] = "invalid"
        else:
            clean = C.clean_html(raw)
            if len(clean) > SIGNATURE_MAX:
                errs["body_html"] = "too_long"
            out["body_html"] = clean
    if "is_default" in d:
        if not isinstance(d["is_default"], bool):
            errs["is_default"] = "invalid"
        out["is_default"] = d["is_default"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _sig_load(cur, c: dict, sid, lock: bool = False) -> dict:
    """Eigene persönliche oder Organisationssignatur; fremde persönliche Signaturen gibt es für niemanden (404)."""
    cur.execute(f"SELECT {SIG_COLS} FROM ccm.signatures WHERE signature_id = %s AND (user_id IS NULL OR user_id = %s)"
                f"{' FOR UPDATE' if lock else ''}", (sid, c["user_id"]))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _sig_write_perm(c: dict, org_scope: bool):
    need(c, "messages.write")
    if org_scope:
        need(c, "signatures.manage_org")


@router.get("/api/mailbox/signatures")
def signatures_list(req: Request):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT {SIG_COLS} FROM ccm.signatures WHERE user_id IS NULL OR user_id = %s
                         ORDER BY (user_id IS NULL), is_default DESC, lower(name)""", (c["user_id"],))
        return {"items": [_sig_out(r) for r in cur.fetchall()], "next_cursor": None}


@router.get("/api/mailbox/signatures/insert")
def signatures_insert(req: Request, signature_id: str | None = None):
    """Signatur zum Einfügen im Composer: gewählte, sonst eigene Standard-, sonst Organisations-Standardsignatur, sonst null.
    Der Server hängt Signaturen nie selbst an (keine doppelte Signatur)."""
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        if signature_id:
            r = _sig_load(cur, c, _uuid(signature_id, "signature_id"))
        else:
            cur.execute(f"""SELECT {SIG_COLS} FROM ccm.signatures WHERE is_default AND (user_id = %s OR user_id IS NULL)
                             ORDER BY (user_id IS NULL) LIMIT 1""", (c["user_id"],))
            r = cur.fetchone()
    return {"signature": _sig_out(r) if r else None}


@router.post("/api/mailbox/signatures", status_code=201)
def signatures_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 50_000)
    scope = d.get("scope", "personal")
    if scope not in ("personal", "org"):
        raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
    _sig_write_perm(c, scope == "org")
    s = _sig_input(d, partial=False)
    owner = None if scope == "org" else c["user_id"]
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.signatures WHERE user_id IS NOT DISTINCT FROM %s", (owner,))
        if cur.fetchone()["n"] >= MAX_SIGNATURES:
            raise Fail(409, "too_many_signatures", {"max": MAX_SIGNATURES})
        if s.get("is_default"):
            cur.execute("UPDATE ccm.signatures SET is_default = false WHERE is_default AND user_id IS NOT DISTINCT FROM %s", (owner,))
        cur.execute(f"""INSERT INTO ccm.signatures(org_id, user_id, name, body_html, is_default, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s) RETURNING {SIG_COLS}""",
                    (c["org_id"], owner, s["name"], s["body_html"], bool(s.get("is_default")), c["user_id"]))
        r = cur.fetchone()
        audit(cur, c, "signature.created", "signature", str(r["signature_id"]), {"scope": scope}, req)
    return _sig_out(r)


@router.patch("/api/mailbox/signatures/{signature_id}")
def signatures_patch(req: Request, signature_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 50_000)
    s = _sig_input(d, partial=True)
    with db.tenant(c["org_id"]) as cur:
        r = _sig_load(cur, c, signature_id, lock=True)
        _sig_write_perm(c, r["user_id"] is None)
        if not s:
            return _sig_out(r)
        if s.get("is_default"):
            cur.execute("UPDATE ccm.signatures SET is_default = false WHERE is_default AND user_id IS NOT DISTINCT FROM %s "
                        "AND signature_id <> %s", (r["user_id"], signature_id))
        cur.execute(f"UPDATE ccm.signatures SET {', '.join(f'{k} = %s' for k in s)}, updated_at = now() WHERE signature_id = %s "
                    f"RETURNING {SIG_COLS}", list(s.values()) + [signature_id])
        r = cur.fetchone()
        audit(cur, c, "signature.updated", "signature", str(signature_id), {"fields": sorted(s)}, req)
    return _sig_out(r)


@router.delete("/api/mailbox/signatures/{signature_id}", status_code=204)
def signatures_delete(req: Request, signature_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        r = _sig_load(cur, c, signature_id, lock=True)
        _sig_write_perm(c, r["user_id"] is None)
        cur.execute("DELETE FROM ccm.signatures WHERE signature_id = %s", (signature_id,))
        audit(cur, c, "signature.deleted", "signature", str(signature_id), None, req)
    return Response(status_code=204)


# ---------------------------------------------------------------- Vorlagen (nur kind = 'regular'; 'newsletter' gehört dem Strang Kampagnen)
def _tpl_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    name = _text(d, "name", 1, 120, errs, not partial)
    if name is not None:
        out["name"] = name
    if "subject" in d:
        try:
            out["subject"] = C.safe_header(str(d["subject"] or ""), 250)
        except ValueError:
            errs["subject"] = "invalid"
    if "body_html" in d:
        raw = d["body_html"]
        if raw is not None and not isinstance(raw, str):
            errs["body_html"] = "invalid"
        elif len(raw or "") > 200_000:
            errs["body_html"] = "too_long"
        else:
            out["body_html"] = C.clean_html(raw or "")
    unknown = sorted(p for p in C.placeholders_used(out.get("subject", ""), out.get("body_html", "")) if not C.is_placeholder(p))
    if unknown:
        errs["body_html" if "body_html" in out else "subject"] = "unknown_placeholder"
    if errs:
        raise Fail(422, "invalid", {"fields": errs, **({"unknown_placeholders": unknown} if unknown else {})})
    return out


def _tpl_out(r: dict) -> dict:
    return {"template_id": r["template_id"], "kind": r["kind"], "scope": r["scope"], "name": r["name"], "subject": r["subject"],
            "body_html": r["body_html"], "placeholders": sorted(C.placeholders_used(r["subject"], r["body_html"])),
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def _tpl_load(cur, c: dict, tid, lock: bool = False) -> dict:
    cur.execute(f"""SELECT {TPL_COLS} FROM ccm.mail_templates WHERE template_id = %s AND kind = 'regular'
                     AND (scope = 'org' OR owner_user_id = %s){' FOR UPDATE' if lock else ''}""", (tid, c["user_id"]))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _tpl_write_perm(c: dict, scope: str):
    need(c, "messages.write")
    if scope == "org":
        need(c, "templates.manage_org")


@router.get("/api/mailbox/templates")
def templates_list(req: Request, scope: str = "", q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "messages.read")
    where, args = ["kind = 'regular'", "(scope = 'org' OR owner_user_id = %s)"], [c["user_id"]]
    if scope:
        if scope not in ("org", "personal"):
            raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
        where.append("scope = %s"); args.append(scope)
    if q:
        where.append("name ILIKE %s"); args.append(_like(q[:100]))
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, template_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {TPL_COLS} FROM ccm.mail_templates WHERE {' AND '.join(where)} "
                    "ORDER BY updated_at DESC, template_id DESC LIMIT %s", args + [n + 1])
        rows, nxt = _page(cur.fetchall(), n, "updated_at", "template_id")
    return {"items": [_tpl_out(r) for r in rows], "next_cursor": nxt}


@router.post("/api/mailbox/templates", status_code=201)
def templates_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    scope = d.get("scope", "personal")
    if scope not in ("personal", "org"):
        raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
    if d.get("kind", "regular") != "regular":
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    _tpl_write_perm(c, scope)
    t = _tpl_input(d, partial=False)
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"""INSERT INTO ccm.mail_templates(org_id, kind, scope, owner_user_id, name, subject, body_html, created_by)
                        VALUES (%s,'regular',%s,%s,%s,%s,%s,%s) RETURNING {TPL_COLS}""",
                    (c["org_id"], scope, c["user_id"] if scope == "personal" else None, t["name"], t.get("subject", ""),
                     t.get("body_html", ""), c["user_id"]))
        r = cur.fetchone()
        audit(cur, c, "template.created", "template", str(r["template_id"]), {"scope": scope}, req)
    return _tpl_out(r)


@router.get("/api/mailbox/templates/{template_id}")
def templates_get(req: Request, template_id: uuid.UUID):
    c = ctx(req)
    need(c, "messages.read")
    with db.tenant(c["org_id"]) as cur:
        return _tpl_out(_tpl_load(cur, c, template_id))


@router.patch("/api/mailbox/templates/{template_id}")
def templates_patch(req: Request, template_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw)
    t = _tpl_input(d, partial=True)
    with db.tenant(c["org_id"]) as cur:
        r = _tpl_load(cur, c, template_id, lock=True)
        _tpl_write_perm(c, r["scope"])
        if not t:
            return _tpl_out(r)
        cur.execute(f"UPDATE ccm.mail_templates SET {', '.join(f'{k} = %s' for k in t)}, updated_at = now() WHERE template_id = %s "
                    f"RETURNING {TPL_COLS}", list(t.values()) + [template_id])
        r = cur.fetchone()
        audit(cur, c, "template.updated", "template", str(template_id), {"fields": sorted(t)}, req)
    return _tpl_out(r)


@router.delete("/api/mailbox/templates/{template_id}", status_code=204)
def templates_delete(req: Request, template_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        r = _tpl_load(cur, c, template_id, lock=True)
        _tpl_write_perm(c, r["scope"])
        cur.execute("DELETE FROM ccm.mail_templates WHERE template_id = %s", (template_id,))
        audit(cur, c, "template.deleted", "template", str(template_id), None, req)
    return Response(status_code=204)


@router.post("/api/mailbox/templates/{template_id}/draft", status_code=201)
def templates_draft(req: Request, template_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Neuer Entwurf mit Betreff und Text der Vorlage. Klassifizierung und Empfänger setzt die Person wie bei jedem Entwurf."""
    c = ctx(req)
    need(c, "messages.write")
    d = body_json(raw, 1000)
    mode = d.get("mode", "conversation")
    if mode not in ("conversation", "individual"):
        raise Fail(422, "invalid", {"fields": {"mode": "invalid"}})
    if mode == "individual":
        need(c, "messages.send_individual")
    LIMIT.check(f"draft:{c['user_id']}", 200, 3600)
    with db.tenant(c["org_id"]) as cur:
        t = _tpl_load(cur, c, template_id)
        cur.execute(f"""INSERT INTO ccm.messages(org_id, created_by, mode, subject, body_html) VALUES (%s,%s,%s,%s,%s)
                        RETURNING {MSG_COLS}""", (c["org_id"], c["user_id"], mode, t["subject"], t["body_html"]))
        m = cur.fetchone()
        audit(cur, c, "message.from_template", "message", str(m["message_id"]), {"template_id": str(template_id)}, req)
        return _msg_out(cur, m)


# ---------------------------------------------------------------- Suche über Unterhaltungen und Nachrichten
@router.get("/api/mailbox/search")
def mailbox_search(req: Request, q: str = "", scope: str = "all", limit: int = 50, cursor: str | None = None):
    """Betreff, Absender/Empfänger und Vorschautext. Einfaches ILIKE mit maskiertem Muster; Seiten über (at, id)."""
    c = ctx(req)
    q = q.strip()
    if not 2 <= len(q) <= 100:
        raise Fail(422, "invalid", {"fields": {"q": "invalid"}})
    if scope not in ("all", "conversations", "messages"):
        raise Fail(422, "invalid", {"fields": {"scope": "invalid"}})
    pat = _like(q)
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with db.tenant(c["org_id"]) as cur:
        parts, args = [], []
        if scope in ("all", "conversations") and "inbox.read" in c["permissions"] and _inbox_enabled(cur, c["org_id"]):
            parts.append("""SELECT 'conversation'::text AS kind, conversation_id AS id, subject, last_from AS party, snippet, folder,
                                   unread, last_message_at AS at, NULL::text AS state, NULL::jsonb AS to_addrs, NULL::text AS mode,
                                   NULL::uuid[] AS contact_ids
                              FROM ccm.conversations
                             WHERE (subject || ' ' || last_from || ' ' || snippet) ILIKE %s""")
            args.append(pat)
        if scope in ("all", "messages") and "messages.read" in c["permissions"]:
            parts.append("""SELECT 'message'::text AS kind, message_id AS id, subject, ''::text AS party, left(body_html, 2000) AS snippet,
                                   mailbox_folder AS folder, false AS unread, updated_at AS at, state, to_addrs, mode,
                                   recipient_contact_ids AS contact_ids
                              FROM ccm.messages WHERE mailbox_folder <> 'deleted' AND (subject ILIKE %s OR to_addrs::text ILIKE %s)""")
            args += [pat, pat]
        if not parts:
            return {"items": [], "next_cursor": None}
        sql = f"SELECT * FROM ({' UNION ALL '.join(parts)}) x"
        if cur_:
            sql += " WHERE (x.at, x.id) < (%s, %s::uuid)"
            args += list(cur_)
        cur.execute(sql + " ORDER BY x.at DESC, x.id DESC LIMIT %s", args + [n + 1])
        rows, nxt = _page(cur.fetchall(), n, "at", "id")
    items = []
    for r in rows:
        if r["kind"] == "conversation":
            items.append({"kind": "conversation", "id": r["id"], "subject": r["subject"], "party": r["party"], "snippet": r["snippet"],
                          "folder": r["folder"], "unread": r["unread"], "state": None, "at": r["at"]})
        else:
            items.append({"kind": "message", "id": r["id"], "subject": r["subject"],
                          "party": _recipient_summary({"mode": r["mode"], "to_addrs": r["to_addrs"], "recipient_contact_ids": r["contact_ids"]}),
                          "snippet": C.snippet(C.html_to_text(r["snippet"] or "")), "folder": _msg_folder(r["state"], r["folder"]),
                          "unread": False, "state": r["state"], "at": r["at"]})
    return {"items": items, "next_cursor": nxt}
