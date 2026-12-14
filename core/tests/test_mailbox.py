"""Strang Postfach: Papierkorb und endgültiges Löschen (API und Worker-Runde), eigene Ordner, Zähler, Sammelaktionen,
Weiterleiten mit Anhängen, Allen antworten, Signaturen, Vorlagen, Suche. Pflicht: Mandantentrennung, Rechte, Eingabeprüfung."""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager

import psycopg
import pytest

from .conftest import connect


# ------------------------------------------------------------------ Hilfen
def inbox_on(su, o):
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (o["org"],))


def att(su, o, direction="in", filename="a.pdf", data=b"%PDF-1.4 test", status="clean"):
    return su.execute("""INSERT INTO ccm.attachments(org_id, direction, filename, content_type, size, sha256, scan_status, data)
                         VALUES (%s,%s,%s,'application/pdf',%s,%s,%s,%s) RETURNING attachment_id""",
                      (o["org"], direction, filename, len(data), hashlib.sha256(data).digest(), status, data)).fetchone()["attachment_id"]


def conversation(su, o, subject="Hello", frm="lan@ext.test", to=(), cc=(), atts=(), body="<p>Original <b>text</b></p><script>x</script>",
                 unread=True):
    inbox_on(su, o)
    cid = su.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, participants, last_from, snippet, message_count, unread)
                        VALUES (%s,%s,lower(%s),%s,%s,'snippet text',1,%s) RETURNING conversation_id""",
                     (o["org"], subject, subject, [frm], "Lan", unread)).fetchone()["conversation_id"]
    iid = su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, message_id_hdr,
                                                         from_email, from_name, to_addrs, cc_addrs, subject, body_html, body_text, received_at)
                        VALUES (%s,%s,%s,'fetched','<m1@ext.test>',%s,'Lan',%s,%s,%s,%s,'Original text',now()) RETURNING inbound_id""",
                     (o["org"], cid, uuid.uuid4().hex, frm, json.dumps([{"email": e, "name": None} for e in to]),
                      json.dumps([{"email": e, "name": None} for e in cc]), subject, body)).fetchone()["inbound_id"]
    for i, a in enumerate(atts):
        su.execute("INSERT INTO ccm.inbound_attachments(org_id, inbound_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                   (o["org"], iid, a, i))
    return cid, iid


def sent_message(su, o, subject="Sent one", atts=()):
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, body_html, to_addrs, sender_id)
                        VALUES (%s,%s,'conversation','regular','sent',%s,'<p>Body</p>',%s,%s) RETURNING message_id""",
                     (o["org"], o["user"], subject, json.dumps([{"email": "x@ext.test", "name": "X"}]), o["sender"])).fetchone()["message_id"]
    jid = su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, status, provider_email_id)
                        VALUES (%s,%s,'conversation','sent',%s) RETURNING job_id""", (o["org"], mid, uuid.uuid4().hex)).fetchone()["job_id"]
    su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, status)
                  VALUES (%s,%s,%s,'x@ext.test','x@ext.test','to','delivered')""", (o["org"], mid, jid))
    for i, a in enumerate(atts):
        su.execute("INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                   (o["org"], mid, a, i))
    return mid


def second_user(su, o, role="sender"):
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, 'U2') RETURNING user_id""",
                     (f"sub2-{uuid.uuid4()}", f"u2-{uuid.uuid4().hex[:6]}@x.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (o["org"], uid, role))
    return {"org": o["org"], "user": uid, "sender": o["sender"]}


# ------------------------------------------------------------------ Funktionen, Rechte
def test_features_and_permissions(api, orgs, su):
    a, _ = orgs
    f = api(a).get("/api/mailbox/features").json()
    assert f["trash"]["enabled"] and f["templates"]["enabled"] and f["custom_folders"]["enabled"] is False
    inbox_on(su, a)
    assert api(a).get("/api/mailbox/features").json()["reply_all"]["enabled"]
    perms = api(a).get("/api/me").json()["permissions"]
    assert {"templates.manage_org", "signatures.manage_org", "mailbox.delete"} <= set(perms)
    perms = api(a, "sender").get("/api/me").json()["permissions"]
    assert "templates.manage_org" not in perms and "mailbox.delete" not in perms


def test_viewer_cannot_write(api, orgs, su):
    a, _ = orgs
    cid, iid = conversation(su, a)
    v = api(a, "viewer")
    assert v.post("/api/mailbox/folders", json={"name": "X"}).status_code == 403
    assert v.post(f"/api/mailbox/conversations/{cid}/trash").status_code == 403
    assert v.post("/api/mailbox/conversations/bulk", json={"ids": [str(cid)], "action": "mark_read"}).status_code == 403
    assert v.post("/api/mailbox/drafts", json={"reply_mode": "forward", "inbound_id": str(iid)}).status_code == 403
    assert v.post("/api/mailbox/templates", json={"name": "T"}).status_code == 403
    assert v.post("/api/mailbox/signatures", json={"name": "S", "body_html": "x"}).status_code == 403
    # lesen darf der Betrachter
    assert v.get("/api/mailbox/counters").status_code == 200
    assert v.get("/api/mailbox/conversations?folder=inbox").status_code == 200


# ------------------------------------------------------------------ Papierkorb: Unterhaltungen
def test_conversation_trash_restore_and_auto_restore(api, orgs, su):
    a, _ = orgs
    cid, _ = conversation(su, a)
    ca = api(a)
    r = ca.post(f"/api/mailbox/conversations/{cid}/trash")
    assert r.status_code == 200 and r.json()["folder"] == "trash" and r.json()["trashed_at"]
    assert [x["conversation_id"] for x in ca.get("/api/mailbox/conversations?folder=trash").json()["items"]] == [str(cid)]
    assert ca.get("/api/mailbox/conversations?folder=inbox").json()["items"] == []
    assert ca.get("/api/conversations?folder=inbox").json()["items"] == []        # bestehende Liste zeigt ihn nicht
    cnt = ca.get("/api/mailbox/counters").json()
    assert cnt["folders"]["trash"] == {"total": 1, "unread": 1} and cnt["trash_total"] == 1
    r = ca.post(f"/api/mailbox/conversations/{cid}/restore")
    assert r.json()["folder"] == "inbox" and r.json()["trashed_at"] is None
    assert ca.post(f"/api/mailbox/conversations/{cid}/restore").json()["error"] == "not_in_trash"
    # Archiv -> Papierkorb -> zurück ins Archiv
    ca.patch(f"/api/conversations/{cid}", json={"folder": "archive"})
    ca.post(f"/api/mailbox/conversations/{cid}/trash")
    assert ca.post(f"/api/mailbox/conversations/{cid}/restore").json()["folder"] == "archive"
    # neue Mail (wie im Worker) holt sie aus dem Papierkorb
    ca.post(f"/api/mailbox/conversations/{cid}/trash")
    su.execute("""UPDATE ccm.conversations SET message_count = message_count + 1, unread = true,
                    folder = CASE WHEN folder = 'archive' THEN 'inbox' ELSE folder END WHERE conversation_id = %s""", (cid,))
    row = su.execute("SELECT folder, trashed_at FROM ccm.conversations WHERE conversation_id = %s", (cid,)).fetchone()
    assert row["folder"] == "inbox" and row["trashed_at"] is None


def test_conversation_delete_permanently(api, orgs, su):
    a, b = orgs
    a1 = att(su, a)
    cid, iid = conversation(su, a, atts=[a1])
    reply = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, conversation_id) VALUES (%s,%s,'conversation',%s)
                          RETURNING message_id""", (a["org"], a["user"], cid)).fetchone()["message_id"]
    assert api(a).delete(f"/api/mailbox/conversations/{cid}").json()["error"] == "not_in_trash"
    api(a).post(f"/api/mailbox/conversations/{cid}/trash")
    assert api(a, "sender").delete(f"/api/mailbox/conversations/{cid}").status_code == 403
    assert api(b).delete(f"/api/mailbox/conversations/{cid}").status_code in (403, 404)   # b: Posteingang aus oder fremd
    inbox_on(su, b)
    assert api(b).delete(f"/api/mailbox/conversations/{cid}").status_code == 404
    assert api(a).delete(f"/api/mailbox/conversations/{cid}").status_code == 204
    assert su.execute("SELECT count(*) AS n FROM ccm.conversations WHERE conversation_id = %s", (cid,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.inbound_messages WHERE inbound_id = %s", (iid,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.attachments WHERE attachment_id = %s", (a1,)).fetchone()["n"] == 0
    assert su.execute("SELECT conversation_id FROM ccm.messages WHERE message_id = %s", (reply,)).fetchone()["conversation_id"] is None
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE action = 'mailbox.deleted' AND target_id = %s",
                      (str(cid),)).fetchone()["n"] == 1


# ------------------------------------------------------------------ Papierkorb: Nachrichten
def test_message_trash_restore_delete(api, orgs, su):
    a, b = orgs
    ca = api(a)
    d = ca.post("/api/messages", json={"mode": "conversation"}).json()
    r = ca.post(f"/api/mailbox/messages/{d['message_id']}/trash")
    assert r.status_code == 200
    assert [x["message_id"] for x in ca.get("/api/mailbox/messages?folder=trash").json()["items"]] == [d["message_id"]]
    assert ca.get("/api/mailbox/messages?folder=drafts").json()["items"] == []
    assert ca.get("/api/mailbox/counters").json()["messages"]["trash"] == 1
    # Entwurf im Papierkorb wird nie versendet (Sperre im Datenbankkern)
    with pytest.raises(psycopg.Error, match="ccm:send_blocked"):
        su.execute("UPDATE ccm.messages SET state = 'queued', classification = 'regular' WHERE message_id = %s", (d["message_id"],))
    assert ca.post(f"/api/mailbox/messages/{d['message_id']}/restore").status_code == 200
    assert [x["message_id"] for x in ca.get("/api/mailbox/messages?folder=drafts").json()["items"]] == [d["message_id"]]
    # laufender Versand nicht in den Papierkorb
    q = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state) VALUES (%s,%s,'conversation','regular','queued')
                      RETURNING message_id""", (a["org"], a["user"])).fetchone()["message_id"]
    assert ca.post(f"/api/mailbox/messages/{q}/trash").json()["error"] == "message_in_progress"
    # gesendete Nachricht: endgültig löschen -> inhaltsleere Hülle (Jobs/Empfänger pseudonymisiert bleiben); fremder Mandant 404
    out_att = att(su, a, direction="out")
    mid = sent_message(su, a, atts=[out_att])
    assert api(b).post(f"/api/mailbox/messages/{mid}/trash").status_code == 404
    assert ca.delete(f"/api/mailbox/messages/{mid}").json()["error"] == "not_in_trash"
    ca.post(f"/api/mailbox/messages/{mid}/trash")
    assert api(b).delete(f"/api/mailbox/messages/{mid}").status_code == 404
    assert api(a, "sender").delete(f"/api/mailbox/messages/{mid}").status_code == 403
    ca = api(a)
    assert ca.delete(f"/api/mailbox/messages/{mid}").status_code == 204
    m = su.execute("SELECT subject, body_html, to_addrs, mailbox_folder FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()
    assert (m["subject"], m["body_html"], m["to_addrs"], m["mailbox_folder"]) == ("", "", [], "deleted")
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (mid,)).fetchone()["n"] == 1
    assert su.execute("SELECT email_norm FROM ccm.message_recipients WHERE message_id = %s", (mid,)).fetchone()["email_norm"] \
        .startswith("deleted-")
    assert ca.get(f"/api/messages/{mid}").status_code == 404
    assert ca.delete(f"/api/mailbox/messages/{mid}").status_code == 404
    assert su.execute("SELECT count(*) AS n FROM ccm.attachments WHERE attachment_id = %s", (out_att,)).fetchone()["n"] == 0


def test_trash_empty(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    cid, _ = conversation(su, a)
    ca.post(f"/api/mailbox/conversations/{cid}/trash")
    for _ in range(2):
        m = ca.post("/api/messages", json={"mode": "conversation"}).json()
        ca.post(f"/api/mailbox/messages/{m['message_id']}/trash")
    assert api(a, "sender").post("/api/mailbox/trash/empty").status_code == 403
    r = api(a).post("/api/mailbox/trash/empty").json()
    assert r == {"deleted": 3, "in_use": 0, "too_recent": 0, "remaining": 0}


# ------------------------------------------------------------------ Worker-Runde: endgültig nach 30 Tagen
def test_purge_due(api, orgs, su, monkeypatch):
    a, b = orgs
    old_c, _ = conversation(su, a)
    new_c, _ = conversation(su, a)
    old_m = sent_message(su, b)
    for cid in (old_c, new_c):
        su.execute("UPDATE ccm.conversations SET folder = 'trash' WHERE conversation_id = %s", (cid,))
    su.execute("UPDATE ccm.messages SET mailbox_folder = 'trash', trashed_at = now() - interval '31 days' WHERE message_id = %s", (old_m,))
    su.execute("UPDATE ccm.conversations SET trashed_at = now() - interval '31 days' WHERE conversation_id = %s", (old_c,))
    # Rechte: die API-Rolle darf die Runde nicht ausführen
    with connect("ccm_app") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT ccm.mailbox_purge_due(10)")
    from ccm import w_mailbox

    @contextmanager
    def worker_cursor():
        with connect("ccm_worker") as conn, conn.cursor() as cur:
            yield cur
    monkeypatch.setattr(w_mailbox.db, "system", worker_cursor)
    assert w_mailbox.purge_round(force=True) == 2
    assert w_mailbox.purge_round() == 0          # Intervall: nicht sofort erneut
    assert su.execute("SELECT count(*) AS n FROM ccm.conversations WHERE conversation_id = %s", (old_c,)).fetchone()["n"] == 0
    assert su.execute("SELECT folder FROM ccm.conversations WHERE conversation_id = %s", (new_c,)).fetchone()["folder"] == "trash"
    assert su.execute("SELECT mailbox_folder FROM ccm.messages WHERE message_id = %s", (old_m,)).fetchone()["mailbox_folder"] == "deleted"
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE action = 'mailbox.purged' AND target_id = ANY(%s)",
                      ([str(old_c), str(old_m)],)).fetchone()["n"] == 2
    with connect("ccm_worker") as c:
        assert c.execute("SELECT ccm.mailbox_purge_due(10) AS n").fetchone()["n"] == 0


# ------------------------------------------------------------------ Eigene Ordner und Zähler
def test_custom_folders(api, orgs, su):
    a, b = orgs
    cid, _ = conversation(su, a)
    inbox_on(su, b)
    ca, cb = api(a), api(b)
    assert ca.post("/api/mailbox/folders", json={"name": "", "color": "#ff0000"}).status_code == 422
    assert ca.post("/api/mailbox/folders", json={"name": "Events", "color": "red"}).json()["details"]["fields"]["color"] == "invalid"
    f = ca.post("/api/mailbox/folders", json={"name": "Events", "color": "#ff0000", "position": 1})
    assert f.status_code == 201
    fid = f.json()["folder_id"]
    assert ca.post("/api/mailbox/folders", json={"name": " events "}).json()["error"] == "folder_exists"
    assert [x["name"] for x in ca.get("/api/mailbox/folders").json()["items"]] == ["Events"]
    assert cb.get("/api/mailbox/folders").json()["items"] == []
    assert cb.patch(f"/api/mailbox/folders/{fid}", json={"name": "X"}).status_code == 404
    assert cb.put(f"/api/mailbox/conversations/{cid}/custom-folder", json={"custom_folder_id": fid}).status_code == 404
    # fremder Ordner an eigener Unterhaltung: 404
    fb = cb.post("/api/mailbox/folders", json={"name": "B"}).json()["folder_id"]
    assert ca.put(f"/api/mailbox/conversations/{cid}/custom-folder", json={"custom_folder_id": fb}).status_code == 404
    r = ca.put(f"/api/mailbox/conversations/{cid}/custom-folder", json={"custom_folder_id": fid, "archive": True}).json()
    assert r["custom_folder_id"] == fid and r["folder"] == "archive"
    assert [x["conversation_id"] for x in ca.get(f"/api/mailbox/conversations?custom_folder_id={fid}").json()["items"]] == [str(cid)]
    cnt = ca.get("/api/mailbox/counters").json()
    assert cnt["custom"] == [{"folder_id": fid, "total": 1, "unread": 1}]
    assert cnt["folders"]["archive"]["unread"] == 1
    assert ca.patch(f"/api/mailbox/folders/{fid}", json={"name": "Termine"}).json()["name"] == "Termine"
    assert ca.get(f"/api/mailbox/conversations?custom_folder_id={uuid.uuid4()}").status_code == 404
    assert ca.delete(f"/api/mailbox/folders/{fid}").status_code == 204
    assert su.execute("SELECT custom_folder_id, org_id FROM ccm.conversations WHERE conversation_id = %s", (cid,)).fetchone() == \
        {"custom_folder_id": None, "org_id": a["org"]}
    # Datenbank: Ordner eines anderen Mandanten ist nicht zuordenbar (zusammengesetzter Fremdschlüssel)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        su.execute("UPDATE ccm.conversations SET custom_folder_id = %s WHERE conversation_id = %s", (fb, cid))


def test_mailbox_requires_inbox_for_conversations(api, orgs):
    a, _ = orgs
    assert api(a).get("/api/mailbox/conversations").json()["error"] == "not_available_yet"
    assert api(a).get("/api/mailbox/counters").json()["folders"] is None


# ------------------------------------------------------------------ Sammelaktionen
def test_bulk(api, orgs, su):
    a, b = orgs
    c1, _ = conversation(su, a)
    c2, _ = conversation(su, a)
    cb_, _ = conversation(su, b)
    ca = api(a)
    assert ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(uuid.uuid4())] * 201, "action": "mark_read"}).status_code == 422
    assert ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "explode"}).status_code == 422
    assert ca.post("/api/mailbox/conversations/bulk", json={"ids": ["nope"], "action": "mark_read"}).status_code == 422
    assert ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "move", "folder": "trash"}).status_code == 422
    r = ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1), str(c2), str(cb_)], "action": "mark_read"}).json()
    assert r == {"updated": 2, "skipped": [str(cb_)]}
    assert su.execute("SELECT unread FROM ccm.conversations WHERE conversation_id = %s", (cb_,)).fetchone()["unread"] is True
    r = ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1), str(c2)], "action": "trash"}).json()
    assert r["updated"] == 2 and ca.get("/api/mailbox/counters").json()["folders"]["trash"]["total"] == 2
    r = ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "restore"}).json()
    assert r["updated"] == 1
    r = ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "move", "folder": "archive"}).json()
    assert r["updated"] == 1
    f = ca.post("/api/mailbox/folders", json={"name": "F"}).json()["folder_id"]
    r = ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "set_custom_folder", "custom_folder_id": f}).json()
    assert r["updated"] == 1
    assert ca.post("/api/mailbox/conversations/bulk", json={"ids": [str(c1)], "action": "set_custom_folder",
                                                            "custom_folder_id": str(uuid.uuid4())}).status_code == 404


# ------------------------------------------------------------------ Weiterleiten, Allen antworten
def test_forward_inbound_with_attachments(api, orgs, su):
    a, b = orgs
    clean = att(su, a)
    infected = att(su, a, filename="b.pdf", status="infected")
    exe = att(su, a, filename="c.exe", data=b"MZ...")
    cid, iid = conversation(su, a, subject="Re: Meeting", atts=[clean, infected, exe])
    r = api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "inbound_id": str(iid)})
    assert r.status_code == 201
    m = r.json()
    assert m["subject"] == "Fwd: Meeting" and m["to"] == [] and m["classification"] is None and m["mode"] == "conversation"
    assert m["conversation_id"] is None and m["reply_mode"] == "forward"
    assert "Forwarded message" in m["body_html"] and "<blockquote>" in m["body_html"] and "<script" not in m["body_html"]
    assert "lan@ext.test" in m["body_html"]
    assert len(m["attachments"]) == 1 and m["attachments"][0]["scan_status"] == "clean"
    new_id = m["attachments"][0]["attachment_id"]
    assert str(new_id) != str(clean)
    assert su.execute("SELECT direction FROM ccm.attachments WHERE attachment_id = %s", (new_id,)).fetchone()["direction"] == "out"
    assert sorted(s["reason"] for s in m["skipped_attachments"]) == ["attachment_not_clean", "file_type_not_allowed"]
    # Kopie ist als ausgehender Anhang für den Entwurf verwendbar (PATCH verlangt direction 'out')
    p = api(a).patch(f"/api/messages/{m['message_id']}", json={"version": m["version"], "attachment_ids": [str(new_id)]})
    assert p.status_code == 200
    # fremder Mandant
    inbox_on(su, b)
    assert api(b).post("/api/mailbox/drafts", json={"reply_mode": "forward", "inbound_id": str(iid)}).status_code == 404
    # über die Unterhaltung (letzte eingegangene Mail)
    assert api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "conversation_id": str(cid)}).status_code == 201
    assert api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward"}).status_code == 422
    assert api(a).post("/api/mailbox/drafts", json={"reply_mode": "nope", "inbound_id": str(iid)}).status_code == 422


def test_forward_sent_message(api, orgs, su):
    a, b = orgs
    out_att = att(su, a, direction="out")
    mid = sent_message(su, a, subject="Agenda", atts=[out_att])
    m = api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "message_id": str(mid)}).json()
    assert m["subject"] == "Fwd: Agenda" and [str(x["attachment_id"]) for x in m["attachments"]] == [str(out_att)]
    assert "x@ext.test" in m["body_html"]
    assert api(b).post("/api/mailbox/drafts", json={"reply_mode": "forward", "message_id": str(mid)}).status_code == 404
    d = api(a).post("/api/messages", json={"mode": "conversation"}).json()
    assert api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "message_id": d["message_id"]}).json()["error"] == "not_sent"


def test_reply_and_reply_all(api, orgs, su):
    a, b = orgs
    own_from, own_reply = f"hallo@notify.{a['org']}.test", f"hallo@{a['org']}.test"
    cid, iid = conversation(su, a, subject="Plans", frm="lan@ext.test", to=[own_from, "mai@ext.test"], cc=[own_reply, "hoa@ext.test", "MAI@ext.test"])
    ca = api(a)
    r = ca.post("/api/mailbox/drafts", json={"reply_mode": "reply_all", "conversation_id": str(cid)}).json()
    assert [x["email"] for x in r["to"]] == ["lan@ext.test"]
    assert [x["email"] for x in r["cc"]] == ["mai@ext.test", "hoa@ext.test"]
    assert r["subject"] == "Re: Plans" and str(r["conversation_id"]) == str(cid) and r["classification"] is None
    row = su.execute("SELECT in_reply_to, references_hdr FROM ccm.messages WHERE message_id = %s", (r["message_id"],)).fetchone()
    assert row["in_reply_to"] == "<m1@ext.test>"
    r = ca.post("/api/mailbox/drafts", json={"reply_mode": "reply", "inbound_id": str(iid)}).json()
    assert [x["email"] for x in r["to"]] == ["lan@ext.test"] and r["cc"] == []
    assert api(a, "viewer").post("/api/mailbox/drafts", json={"reply_mode": "reply", "inbound_id": str(iid)}).status_code == 403
    inbox_on(su, b)
    assert api(b).post("/api/mailbox/drafts", json={"reply_mode": "reply_all", "conversation_id": str(cid)}).status_code == 404


# ------------------------------------------------------------------ Signaturen
def test_signatures(api, orgs, su):
    a, b = orgs
    ca = api(a)
    s1 = ca.post("/api/mailbox/signatures", json={"name": "Short", "body_html": "<p>Lan</p><script>alert(1)</script>",
                                                   "is_default": True}).json()
    assert "<script" not in s1["body_html"] and s1["is_default"] and s1["scope"] == "personal"
    s2 = ca.post("/api/mailbox/signatures", json={"name": "Long", "body_html": "<p>Lan, SheSlays</p>", "is_default": True}).json()
    items = {x["signature_id"]: x for x in ca.get("/api/mailbox/signatures").json()["items"]}
    assert items[s2["signature_id"]]["is_default"] and not items[s1["signature_id"]]["is_default"]
    assert ca.get("/api/mailbox/signatures/insert").json()["signature"]["signature_id"] == s2["signature_id"]
    assert ca.get(f"/api/mailbox/signatures/insert?signature_id={s1['signature_id']}").json()["signature"]["name"] == "Short"
    assert ca.post("/api/mailbox/signatures", json={"name": "Big", "body_html": "<p>" + "x" * 5001 + "</p>"}).json()["details"]["fields"] == \
        {"body_html": "too_long"}
    assert ca.post("/api/mailbox/signatures", json={"name": "", "body_html": "x"}).status_code == 422
    # Organisationssignatur nur mit signatures.manage_org
    other = second_user(su, a, "sender")
    cs = api(other, "sender")
    assert cs.post("/api/mailbox/signatures", json={"name": "Org", "body_html": "<p>Org</p>", "scope": "org"}).status_code == 403
    org_sig = ca.post("/api/mailbox/signatures", json={"name": "Org", "body_html": "<p>Org</p>", "scope": "org", "is_default": True}).json()
    assert org_sig["scope"] == "org"
    # zweite Person sieht die Organisationssignatur, aber keine fremde persönliche
    assert cs.get("/api/mailbox/signatures/insert").json()["signature"]["signature_id"] == org_sig["signature_id"]
    assert {x["signature_id"] for x in cs.get("/api/mailbox/signatures").json()["items"]} == {org_sig["signature_id"]}
    assert cs.patch(f"/api/mailbox/signatures/{s1['signature_id']}", json={"name": "X"}).status_code == 404
    assert cs.delete(f"/api/mailbox/signatures/{org_sig['signature_id']}").status_code == 403
    # fremder Mandant
    assert api(b).patch(f"/api/mailbox/signatures/{s1['signature_id']}", json={"name": "X"}).status_code == 404
    assert api(b).get(f"/api/mailbox/signatures/insert?signature_id={s1['signature_id']}").status_code == 404
    assert ca.patch(f"/api/mailbox/signatures/{s1['signature_id']}", json={"is_default": True}).json()["is_default"]
    assert ca.delete(f"/api/mailbox/signatures/{s1['signature_id']}").status_code == 204
    assert ca.delete(f"/api/mailbox/signatures/{s2['signature_id']}").status_code == 204
    assert ca.get("/api/mailbox/signatures/insert").json()["signature"]["scope"] == "org"


# ------------------------------------------------------------------ Vorlagen
def test_templates(api, orgs, su):
    a, b = orgs
    ca = api(a)
    other = second_user(su, a, "sender")
    cs = api(other, "sender")
    assert cs.post("/api/mailbox/templates", json={"name": "Org", "scope": "org"}).status_code == 403
    assert ca.post("/api/mailbox/templates", json={"name": "T", "body_html": "{{nickname}}"}).json()["details"]["unknown_placeholders"] == \
        ["nickname"]
    assert ca.post("/api/mailbox/templates", json={"name": "T", "kind": "newsletter"}).status_code == 422
    assert ca.post("/api/mailbox/templates", json={"name": "T", "subject": "a\nb"}).status_code == 422
    t_org = ca.post("/api/mailbox/templates", json={"name": "Meeting reminder", "scope": "org", "subject": "Meeting {{first_name}}",
                                                     "body_html": "<p>Hi {{first_name}}</p><img src=x>"}).json()
    assert t_org["scope"] == "org" and t_org["placeholders"] == ["first_name"] and "<img" not in t_org["body_html"]
    t_me = ca.post("/api/mailbox/templates", json={"name": "Mine", "body_html": "<p>x</p>"}).json()
    assert t_me["scope"] == "personal"
    # Sichtbarkeit: Organisationsvorlagen für alle, persönliche nur für die Person
    assert {x["template_id"] for x in cs.get("/api/mailbox/templates").json()["items"]} == {t_org["template_id"]}
    assert cs.get(f"/api/mailbox/templates/{t_me['template_id']}").status_code == 404
    assert cs.patch(f"/api/mailbox/templates/{t_org['template_id']}", json={"name": "X"}).status_code == 403
    assert [x["name"] for x in ca.get("/api/mailbox/templates?q=remind").json()["items"]] == ["Meeting reminder"]
    assert ca.get("/api/mailbox/templates?scope=personal").json()["items"][0]["template_id"] == t_me["template_id"]
    # newsletter-Vorlagen (Strang Kampagnen) sind hier unsichtbar
    nl = su.execute("""INSERT INTO ccm.mail_templates(org_id, kind, scope, name) VALUES (%s,'newsletter','org','NL')
                       RETURNING template_id""", (a["org"],)).fetchone()["template_id"]
    assert ca.get(f"/api/mailbox/templates/{nl}").status_code == 404
    assert all(x["kind"] == "regular" for x in ca.get("/api/mailbox/templates").json()["items"])
    # Entwurf aus Vorlage
    d = cs.post(f"/api/mailbox/templates/{t_org['template_id']}/draft", json={"mode": "individual"})
    assert d.status_code == 201 and d.json()["subject"] == "Meeting {{first_name}}" and d.json()["classification"] is None
    viewer = second_user(su, a, "viewer")
    assert api(viewer, "viewer").post(f"/api/mailbox/templates/{t_org['template_id']}/draft", json={}).status_code == 403
    # fremder Mandant
    cb = api(b)
    assert cb.get(f"/api/mailbox/templates/{t_org['template_id']}").status_code == 404
    assert cb.post(f"/api/mailbox/templates/{t_org['template_id']}/draft", json={}).status_code == 404
    assert cb.delete(f"/api/mailbox/templates/{t_org['template_id']}").status_code == 404
    assert ca.patch(f"/api/mailbox/templates/{t_org['template_id']}", json={"name": "Reminder"}).json()["name"] == "Reminder"
    assert ca.delete(f"/api/mailbox/templates/{t_me['template_id']}").status_code == 204


# ------------------------------------------------------------------ Suche
def test_search(api, orgs, su):
    a, b = orgs
    conversation(su, a, subject="Quarterly meeting")
    sent_message(su, a, subject="Meeting notes 100%")
    conversation(su, b, subject="Meeting at b")
    ca = api(a)
    r = ca.get("/api/mailbox/search?q=meeting").json()
    assert sorted(x["kind"] for x in r["items"]) == ["conversation", "message"]
    assert "Meeting at b" not in [x["subject"] for x in r["items"]]
    assert ca.get("/api/mailbox/search?q=m").status_code == 422
    assert ca.get("/api/mailbox/search?q=meeting&scope=x").status_code == 422
    # Sonderzeichen wirken nur als Text
    assert [x["subject"] for x in ca.get("/api/mailbox/search?q=100%25").json()["items"]] == ["Meeting notes 100%"]
    assert ca.get("/api/mailbox/search?q=_%25").json()["items"] == []
    # Seiten
    p1 = ca.get("/api/mailbox/search?q=meeting&limit=1").json()
    assert len(p1["items"]) == 1 and p1["next_cursor"]
    p2 = ca.get(f"/api/mailbox/search?q=meeting&limit=1&cursor={p1['next_cursor']}").json()
    assert len(p2["items"]) == 1 and p2["items"][0]["id"] != p1["items"][0]["id"] and p2["next_cursor"] is None
    assert [x["kind"] for x in ca.get("/api/mailbox/search?q=meeting&scope=messages").json()["items"]] == ["message"]
    # Betrachter ohne Posteingang-Recht? viewer hat inbox.read: sieht beides; Empfängersuche
    assert len(api(a, "viewer").get("/api/mailbox/search?q=x@ext").json()["items"]) == 1
