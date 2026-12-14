"""Strang Zusammenarbeit: Kommentare (Markdown-lite, Erwähnungen, Bearbeitungsfenster, Verlauf), Benachrichtigungen, Zuweisung,
Bearbeitungsstatus, Verlauf je Element, gemeinsame Entwürfe (Teilen, Sperre, Versionskonflikt), Freigabeprozess, Polling,
Aufräumen. Pflicht: Mandantentrennung, Rechte je Rolle, Eingabeprüfung.

Tests mit dem Versandweg (/send, PATCH, /schedule) brauchen docs/patches/collab-send-approval.patch und werden ohne ihn
übersprungen. Der Freigabekern (Anfrage -> Freigabe -> Job) wird zusätzlich ohne Patch über die SQL-Funktion geprüft.
Kein externer Dienst: Versand endet in ccm.send_jobs (Resend wird nie aufgerufen)."""
from __future__ import annotations

import hashlib
import inspect
import json
import uuid

import pytest

from .conftest import connect


# ------------------------------------------------------------------ Hilfen
def patched() -> bool:
    from ccm import app as A
    return "approval_gate" in inspect.getsource(A.messages_send)


needs_patch = pytest.mark.skipif("not patched()", reason="docs/patches/collab-send-approval.patch nicht angewendet")


def inbox_on(su, o):
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (o["org"],))


def conversation(su, o, subject="Anfrage Termin", frm="lan@ext.test"):
    inbox_on(su, o)
    cid = su.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, participants, last_from, snippet, message_count)
                        VALUES (%s,%s,lower(%s),%s,'Lan','snippet',1) RETURNING conversation_id""",
                     (o["org"], subject, subject, [frm])).fetchone()["conversation_id"]
    su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, from_email, from_name,
                                                   subject, body_html, body_text, received_at)
                  VALUES (%s,%s,%s,'fetched',%s,'Lan',%s,'<p>x</p>','x',now() - interval '1 hour')""",
               (o["org"], cid, uuid.uuid4().hex, frm, subject))
    return str(cid)


def member(su, o, role="sender", name="Mai"):
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, %s) RETURNING user_id""",
                     (f"sub-c-{uuid.uuid4()}", f"{name.lower()}-{uuid.uuid4().hex[:6]}@{o['org']}.test", name)).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (o["org"], uid, role))
    return {"org": o["org"], "user": uid, "sender": o["sender"]}


def item_url(kind, iid, suffix=""):
    return f"/api/collab/items/{kind}/{iid}{suffix}"


def add_rcpt(su, o, email):
    su.execute("INSERT INTO ccm.test_recipients(org_id, email_norm, added_by) VALUES (%s,%s,'test') ON CONFLICT DO NOTHING",
               (o["org"], email.lower()))


def ready_draft(client, su, o, to="kunde@ext.test", subject="Angebot"):
    add_rcpt(su, o, to)
    m = client.post("/api/messages", json={"mode": "conversation"}).json()
    m = client.patch(f"/api/messages/{m['message_id']}", json={
        "version": m["version"], "classification": "regular", "subject": subject, "body_html": "<p>Hallo</p>",
        "to": [{"email": to, "name": "Kunde"}]}).json()
    chk = client.post(f"/api/messages/{m['message_id']}/check").json()
    assert chk["blockers"] == [], chk
    conf = {"version": chk["version"], "recipient_count": chk["recipient_count"], "classification": "regular",
            "accept_warnings": [w["code"] for w in chk["warnings"]]}
    return m, conf


def send(client, mid, conf, key=None):
    return client.post(f"/api/messages/{mid}/send", headers={"Idempotency-Key": key or str(uuid.uuid4())}, json={"confirm": conf})


def settings(su, o, rule="role_sender", exempt=True, approvers=()):
    su.execute("""INSERT INTO ccm.collab_settings(org_id, require_approval_for, approvers_exempt, approver_ids)
                  VALUES (%s,%s,%s,%s::uuid[]) ON CONFLICT (org_id) DO UPDATE SET require_approval_for = EXCLUDED.require_approval_for,
                  approvers_exempt = EXCLUDED.approvers_exempt, approver_ids = EXCLUDED.approver_ids""",
               (o["org"], rule, exempt, [str(x) for x in approvers]))


def sql_request(su, o, user, mid, conf, key=None):
    """Freigabeanfrage direkt über die SQL-Funktion (wie approval_gate), unabhängig vom Patch."""
    key = key or str(uuid.uuid4())
    r = su.execute("SELECT ccm.collab_approval_request(%s,%s,%s,%s,%s,%s,NULL) AS r",
                   (o["org"], user, mid, key, json.dumps(conf), hashlib.sha256(key.encode()).digest())).fetchone()["r"]
    return r, key


def notes(su, user, kind=None):
    rows = su.execute("SELECT * FROM ccm.notifications WHERE user_id = %s ORDER BY created_at", (user,)).fetchall()
    return [r for r in rows if kind is None or r["kind"] == kind]


# ------------------------------------------------------------------ Rechte, Rollen
def test_permissions_and_roles(api, orgs, su):
    a, _ = orgs
    perms = set(api(a).get("/api/me").json()["permissions"])
    assert {"collab.comment", "collab.assign", "approvals.decide"} <= perms
    s = member(su, a, "sender")
    perms = set(api(s, "sender").get("/api/me").json()["permissions"])
    assert {"collab.comment", "collab.assign"} <= perms and "approvals.decide" not in perms
    v = member(su, a, "viewer")
    cv = api(v, "viewer")
    assert not {"collab.comment", "collab.assign"} & set(cv.get("/api/me").json()["permissions"])
    cid = conversation(su, a)
    api(a).post(item_url("conversation", cid, "/comments"), json={"body": "Bitte prüfen"})
    # Betrachter liest, schreibt aber nichts
    assert cv.get(item_url("conversation", cid, "/comments")).json()["items"][0]["body_md"] == "Bitte prüfen"
    assert cv.get(item_url("conversation", cid, "/timeline")).status_code == 200
    assert cv.post(item_url("conversation", cid, "/comments"), json={"body": "x"}).status_code == 403
    assert cv.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": None}).status_code == 403
    assert cv.put(item_url("conversation", cid, "/status"), json={"state": "done"}).status_code == 403
    assert cv.put("/api/collab/settings", json={"require_approval_for": "none"}).status_code == 403
    assert api(s, "sender").put("/api/collab/settings", json={"require_approval_for": "none"}).status_code == 403
    assert cv.get("/api/collab/settings").json()["require_approval_for"] == "none"
    assert cv.get("/api/collab/approvals?scope=to_decide").status_code == 403
    # CSRF-Kopf Pflicht
    r = api(a).post(item_url("conversation", cid, "/comments"), json={"body": "x"}, headers={"X-CCM-Request": "0"})
    assert r.status_code == 403 and r.json()["error"] == "csrf"


# ------------------------------------------------------------------ Kommentare und Erwähnungen
def test_comment_sanitised_and_mentions_validated(api, orgs, su):
    a, b = orgs
    cid = conversation(su, a)
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    body = ("**Wichtig** <script>alert(1)</script> *bitte* `code` [Link](https://beryh.com/a?b=1&c=2) "
            f"https://x.test/p @[{mai['user']}]\n- eins\n- zwei")
    r = ca.post(item_url("conversation", cid, "/comments"), json={"body": body})
    assert r.status_code == 201, r.text
    c = r.json()
    h = c["body_html"]
    assert "<script" not in h and "&lt;script&gt;" in h
    assert "<strong>Wichtig</strong>" in h and "<em>bitte</em>" in h and "<code>code</code>" in h
    assert 'href="https://beryh.com/a?b=1&amp;c=2"' in h and 'rel="noopener noreferrer nofollow"' in h
    assert 'href="https://x.test/p"' in h
    assert f'data-user-id="{mai["user"]}"' in h and "@Mai" in h
    assert "<ul><li>eins</li><li>zwei</li></ul>" in h
    assert c["internal"] is True and c["mentioned"][0]["display_name"] == "Mai" and c["can_edit"] is True
    assert c["mentions"] == [str(mai["user"])] and c["body"] == body.strip()
    assert c["notified"] == 1
    n = notes(su, mai["user"], "mention")
    assert len(n) == 1 and n[0]["data"] == {"comment_id": c["comment_id"]} and n[0]["item_id"] == cid
    # javascript:-Links werden nie zu Links
    h2 = ca.post(item_url("conversation", cid, "/comments"), json={"body": "[x](javascript:alert(1)) <a href=x>y</a>"}).json()["body_html"]
    assert "<a" not in h2.replace("&lt;a", "")
    # Erwähnung eines Nichtmitglieds / einer Person einer anderen Organisation / eines deaktivierten Mitglieds -> 422
    for bad in (uuid.uuid4(), b["user"]):
        r = ca.post(item_url("conversation", cid, "/comments"), json={"body": f"hallo @[{bad}]"})
        assert r.status_code == 422 and r.json()["details"]["fields"]["body"] == "mention_invalid"
        assert r.json()["details"]["invalid_mentions"] == [str(bad)]
    off = member(su, a, "sender", "Alt")
    su.execute("UPDATE ccm.memberships SET status = 'disabled' WHERE user_id = %s", (off["user"],))
    assert ca.post(item_url("conversation", cid, "/comments"), json={"body": f"@[{off['user']}]"}).status_code == 422
    # Eingabeprüfung
    assert ca.post(item_url("conversation", cid, "/comments"), json={"body": " "}).status_code == 422
    assert ca.post(item_url("conversation", cid, "/comments"), json={"body": "x" * 10_001}).status_code == 422
    many = " ".join(f"@[{uuid.uuid4()}]" for _ in range(21))
    assert ca.post(item_url("conversation", cid, "/comments"), json={"body": many}).json()["details"]["fields"]["body"] == "too_many_mentions"
    # keine Mail entsteht aus einem Kommentar
    assert su.execute("SELECT count(*) AS n FROM ccm.messages WHERE org_id = %s", (a["org"],)).fetchone()["n"] == 0


def test_comment_edit_window_delete_and_history(api, orgs, su):
    a, _ = orgs
    cid = conversation(su, a)
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    c = ca.post(item_url("conversation", cid, "/comments"), json={"body": "erste Fassung"}).json()
    url = f"/api/collab/comments/{c['comment_id']}"
    assert ca.patch(url, json={"body": "zweite"}).status_code == 422                       # version fehlt
    assert ca.patch(url, json={"body": "zweite", "version": 7}).status_code == 409
    r = ca.patch(url, json={"body": f"zweite @[{mai['user']}]", "version": 1})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["edited_at"]
    assert len(notes(su, mai["user"], "mention")) == 1                                    # neu erwähnt -> benachrichtigt
    ca.patch(url, json={"body": f"dritte @[{mai['user']}]", "version": 2})
    assert len(notes(su, mai["user"], "mention")) == 1                                    # schon erwähnt -> nicht erneut
    # fremde Kommentare: weder bearbeiten noch löschen
    assert cm.patch(url, json={"body": "x", "version": 3}).status_code == 403
    assert cm.delete(url).status_code == 403
    # Verlauf: Autorin und Inhaber ja, andere nein
    h = ca.get(url + "/history").json()
    assert [x["body_md"] for x in h["items"]] == ["erste Fassung", f"zweite @[{mai['user']}]"]
    assert cm.get(url + "/history").status_code == 403
    # Löschen innerhalb des Fensters: Inhalt weg, Verlauf bleibt
    c2 = cm.post(item_url("conversation", cid, "/comments"), json={"body": "gleich weg"}).json()
    assert cm.delete(f"/api/collab/comments/{c2['comment_id']}").status_code == 204
    items = ca.get(item_url("conversation", cid, "/comments")).json()["items"]
    gone = [x for x in items if x["comment_id"] == c2["comment_id"]][0]
    assert gone["deleted"] and gone["body_html"] == "" and gone["body_md"] == ""
    assert cm.get(f"/api/collab/comments/{c2['comment_id']}/history").json()["items"][0]["body_md"] == "gleich weg"
    assert cm.delete(f"/api/collab/comments/{c2['comment_id']}").status_code == 409
    # nach 15 Minuten: geschlossen (API und zweite Sperre in der DB)
    su.execute("SET session_replication_role = replica")
    su.execute("UPDATE ccm.collab_comments SET created_at = now() - interval '16 minutes' WHERE comment_id = %s", (c["comment_id"],))
    su.execute("SET session_replication_role = DEFAULT")
    r = ca.patch(url, json={"body": "zu spät", "version": 3})
    assert r.status_code == 409 and r.json()["error"] == "edit_window_closed"
    assert ca.delete(url).status_code == 409
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        with pytest.raises(Exception) as e:
            app.execute("UPDATE ccm.collab_comments SET body_md = 'x', version = version + 1 WHERE comment_id = %s", (c["comment_id"],))
        assert "edit_window_closed" in str(e.value)
        with pytest.raises(Exception):
            app.execute("UPDATE ccm.collab_activity SET kind = 'status'")          # nur ergänzen
        with pytest.raises(Exception):
            app.execute("DELETE FROM ccm.collab_activity")


# ------------------------------------------------------------------ Zuweisung, Status, Verlauf, Listen
def test_assignment_status_history_and_views(api, orgs, su):
    a, b = orgs
    cid = conversation(su, a)
    cid2 = conversation(su, a, "Zweite")
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    r = ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": str(mai["user"])})
    assert r.status_code == 200 and r.json()["assignee"]["display_name"] == "Mai" and r.json()["state"] == "open"
    assert r.json()["assignee_id"] == str(mai["user"])
    assert [n["kind"] for n in notes(su, mai["user"])] == ["assignment"]
    # ungültige Zuweisungen
    assert ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": str(b["user"])}).status_code == 422
    assert ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": str(uuid.uuid4())}).status_code == 422
    assert ca.put(item_url("conversation", cid, "/assignment"), json={}).status_code == 422
    assert ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": "nope"}).status_code == 422
    # Status
    for bad in ("snoozed", "closed", "pending", "waiting_customer", None):
        assert ca.put(item_url("conversation", cid, "/state"), json={"state": bad}).status_code == 422
    r = ca.put(item_url("conversation", cid, "/state"), json={"state": "waiting"})
    assert r.json()["state"] == "waiting" and r.json()["state_changed_by"]["user_id"] == str(a["user"])
    assert [n["kind"] for n in notes(su, mai["user"])] == ["assignment", "status_change"]
    # Kommentar auf zugewiesenem Element -> Zugewiesene wird benachrichtigt (ohne Erwähnung)
    ca.post(item_url("conversation", cid, "/comments"), json={"body": "Kunde hat angerufen"})
    assert [n["kind"] for n in notes(su, mai["user"])][-1] == "comment_on_assigned"
    # eigene Handlungen erzeugen keine Benachrichtigung
    cm.put(item_url("conversation", cid, "/status"), json={"status": "in_progress"})     # alter Pfad/Feldname geht auch
    assert len(notes(su, mai["user"])) == 3
    # Ansichten
    mine = cm.get("/api/collab/items?kind=conversation&assigned=me").json()["items"]
    assert [x["item_id"] for x in mine] == [cid] and mine[0]["state"] == "in_progress" and mine[0]["title"] == "Anfrage Termin"
    assert mine[0]["assignee_id"] == str(mai["user"]) and mine[0]["starred"] is False and mine[0]["tags"] == []
    una = ca.get("/api/collab/items?kind=conversation&assigned=none").json()["items"]
    assert [x["item_id"] for x in una] == [cid2]
    assert ca.get(f"/api/collab/items?kind=conversation&assigned={mai['user']}&state=in_progress").json()["items"][0]["item_id"] == cid
    assert ca.get("/api/collab/items?kind=conversation&status=done").json()["items"] == []
    assert len(ca.get("/api/collab/items?kind=conversation&status=active").json()["items"]) == 2
    assert ca.get("/api/collab/items?kind=conversation&status=wild").status_code == 422
    p = ca.get("/api/collab/items?kind=conversation&limit=1").json()
    assert len(p["items"]) == 1 and p["next_cursor"]
    p2 = ca.get(f"/api/collab/items?kind=conversation&limit=1&cursor={p['next_cursor']}").json()
    assert p2["items"][0]["item_id"] != p["items"][0]["item_id"]
    s = cm.get("/api/collab/summary").json()
    assert s["assigned_to_me_active"] == 1 and s["unassigned_inbox_active"] == 1 and s["notifications_unread"] == 3
    assert s["approvals_to_decide"] is None
    # Abgeben
    r = ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": None})
    assert r.json()["assignee"] is None
    # Verlauf: neueste zuerst, mit Mail-Ereignis
    t = ca.get(item_url("conversation", cid, "/timeline")).json()["items"]
    types = [x["type"] for x in t]
    assert types[:5] == ["unassigned", "status", "comment", "status", "assigned"] and types[-1] == "mail_received"
    assert t[0]["data"]["from"]["display_name"] == "Mai" and t[2]["comment"]["body_html"] == "<p>Kunde hat angerufen</p>"
    assert t[1]["data"] == {"from": "waiting", "to": "in_progress"} and t[1]["actor"]["display_name"] == "Mai"
    h = ca.get(item_url("conversation", cid, "/history")).json()["items"]
    assert [(x["id"], x["action"]) for x in h] == [(x["key"], x["type"]) for x in t]
    assert {"id", "actor", "action", "at"} <= set(h[0])
    t1 = ca.get(item_url("conversation", cid, "/timeline?limit=2")).json()
    t2 = ca.get(item_url("conversation", cid, f"/timeline?limit=10&cursor={t1['next_cursor']}")).json()
    assert [x["key"] for x in t1["items"] + t2["items"]] == [x["key"] for x in t]
    # Protokoll ohne Inhalte
    rows = su.execute("SELECT action, details FROM ccm.audit WHERE org_id = %s AND action LIKE 'collab.%%'", (a["org"],)).fetchall()
    assert {"collab.assigned", "collab.status", "collab.comment"} <= {r["action"] for r in rows}
    assert "angerufen" not in json.dumps([r["details"] for r in rows])


def test_message_and_mailbox_thread_items(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    r = ca.put(item_url("message", m["message_id"], "/state"), json={"state": "in_progress"})
    assert r.status_code == 200 and r.json()["state"] == "in_progress" and r.json()["approval"] is None
    assert ca.post(item_url("message", m["message_id"], "/comments"), json={"body": "Entwurf prüfen"}).status_code == 201
    t = [x["type"] for x in ca.get(item_url("message", m["message_id"], "/timeline")).json()["items"]]
    assert t == ["comment", "status", "draft_created"]
    drafts = ca.get("/api/collab/items?kind=message&folder=drafts").json()["items"]
    assert drafts[0]["item_id"] == m["message_id"] and drafts[0]["state"] == "in_progress"
    # Postfach-Faden: nur Formatprüfung
    mb = str(uuid.uuid4())
    tid = f"{mb}:thr-42.abc@x"
    assert ca.put(item_url("mailbox_thread", tid, "/status"), json={"state": "done"}).json()["state"] == "done"
    assert ca.post(item_url("mailbox_thread", tid, "/comments"), json={"body": "intern"}).status_code == 201
    assert ca.get("/api/collab/items?kind=mailbox_thread&status=done").json()["items"][0]["item_id"] == tid
    assert ca.put(item_url("mailbox_thread", tid, "/star"), json={"starred": True}).json()["details"]["fields"]["kind"] == \
        "conversation_only"
    assert ca.post(item_url("mailbox_thread", tid, "/approval"), json={}).status_code == 422
    for bad in (mb, f"{mb}:", f"{mb}:a/b", "x:y", f"{mb}:{'a' * 201}"):
        assert ca.put(item_url("mailbox_thread", bad, "/status"), json={"state": "done"}).status_code == 404
    assert ca.get(item_url("thing", mb)).status_code == 404
    assert ca.get(item_url("message", str(uuid.uuid4()))).status_code == 404
    # Posteingang aus -> Unterhaltungen nicht verfügbar
    assert ca.get(item_url("conversation", str(uuid.uuid4()))).json()["error"] == "not_available_yet"


# ------------------------------------------------------------------ Benachrichtigungen
def test_notifications_list_read_and_privacy(api, orgs, su):
    a, _ = orgs
    cid = conversation(su, a)
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    lan = member(su, a, "admin", "Lan")
    cl = api(lan, "admin")
    for i in range(3):
        ca.post(item_url("conversation", cid, "/comments"), json={"body": f"@[{mai['user']}] Nr. {i} @[{lan['user']}]"})
    assert cm.get("/api/collab/notifications/unread-count").json() == {"unread": 3}
    p = cm.get("/api/collab/notifications?limit=2").json()
    assert len(p["items"]) == 2 and p["next_cursor"]
    n0 = p["items"][0]
    assert n0["kind"] == "mention" and n0["item_title"] == "Anfrage Termin" and n0["actor"]["user_id"] == str(a["user"])
    assert n0["read_at"] is None and "Nr." not in json.dumps(n0)                 # keine Inhalte in Benachrichtigungen
    rest = cm.get(f"/api/collab/notifications?limit=2&cursor={p['next_cursor']}").json()["items"]
    assert len(rest) == 1
    # fremde IDs: wirkungslos
    r = cl.post("/api/collab/notifications/read", json={"ids": [n0["notification_id"]]})
    assert r.json()["changed"] == 0
    assert cm.get("/api/collab/notifications/unread-count").json()["unread"] == 3
    r = cm.post("/api/collab/notifications/read", json={"ids": [n0["notification_id"]]})
    assert r.json() == {"changed": 1, "unread": 2}
    assert len(cm.get("/api/collab/notifications?unread=true").json()["items"]) == 2
    assert cm.post("/api/collab/notifications/read", json={"ids": [n0["notification_id"]], "read": False}).json()["unread"] == 3
    assert cm.post("/api/collab/notifications/read", json={"all": True}).json()["unread"] == 0
    assert cl.get("/api/collab/notifications/unread-count").json()["unread"] == 3             # andere Person unberührt
    assert cm.post("/api/collab/notifications/read", json={"ids": []}).status_code == 422
    assert cm.post("/api/collab/notifications/read", json={"ids": ["x"]}).status_code == 422
    assert ca.get("/api/collab/notifications").json()["items"] == []                          # Handelnde bekommt nichts


# ------------------------------------------------------------------ Mandantentrennung
def test_tenant_isolation(api, orgs, su):
    a, b = orgs
    cid = conversation(su, a)
    inbox_on(su, b)
    ca, cb = api(a), api(b)
    c = ca.post(item_url("conversation", cid, "/comments"), json={"body": "intern A"}).json()
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    settings(su, a, "role_sender")
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    ca.put(f"/api/collab/drafts/{m['message_id']}/share", json={"user_ids": [str(mai["user"])]})
    ca.put(item_url("conversation", cid, "/star"), json={"starred": True})
    md, conf = ready_draft(cm, su, a)
    r, _ = sql_request(su, a, mai["user"], md["message_id"], conf)
    aid = str(r["approval_id"])
    assert cb.get(item_url("conversation", cid)).status_code == 404
    assert cb.put(item_url("conversation", cid, "/star"), json={"starred": True}).status_code == 404
    assert cb.put(item_url("conversation", cid, "/tags"), json={"tags": ["x"]}).status_code == 404
    assert cb.put(item_url("conversation", cid, "/snooze"), json={"snoozed_until": None}).status_code == 404
    assert cb.post(item_url("message", md["message_id"], "/approval"), json={}).status_code == 404
    assert cb.put(f"/api/collab/drafts/{m['message_id']}/share", json={"user_ids": []}).status_code == 404
    assert cb.get(item_url("conversation", cid, "/comments")).status_code == 404
    assert cb.get(item_url("conversation", cid, "/timeline")).status_code == 404
    assert cb.post(item_url("conversation", cid, "/comments"), json={"body": "x"}).status_code == 404
    assert cb.put(item_url("conversation", cid, "/status"), json={"state": "done"}).status_code == 404
    assert cb.patch(f"/api/collab/comments/{c['comment_id']}", json={"body": "x", "version": 1}).status_code == 404
    assert cb.delete(f"/api/collab/comments/{c['comment_id']}").status_code == 404
    assert cb.get(f"/api/collab/comments/{c['comment_id']}/history").status_code == 404
    assert cb.get(f"/api/collab/drafts/{m['message_id']}").status_code == 404
    assert cb.post(f"/api/collab/drafts/{m['message_id']}/lock", json={}).status_code == 404
    assert cb.get(f"/api/collab/approvals/{aid}").status_code == 404
    assert cb.post(f"/api/collab/approvals/{aid}/approve", json={}).status_code == 404
    assert cb.post(f"/api/collab/approvals/{aid}/reject", json={"comment": "nein"}).status_code == 404
    assert cb.get("/api/collab/approvals?scope=all").json()["items"] == []
    assert cb.get("/api/collab/drafts").json()["items"] == []
    assert cb.get("/api/collab/items?kind=conversation").json()["items"] == []
    since = cb.get("/api/collab/changes").json()["cursor"]
    ca.post(item_url("conversation", cid, "/comments"), json={"body": "noch einer"})
    assert ca.get("/api/collab/changes", params={"since": since}).json()["items"][0]["item_id"] == cid
    assert cb.get("/api/collab/changes", params={"since": since}).json()["items"] == []
    assert str(b["user"]) not in [x["user_id"] for x in ca.get("/api/collab/members").json()["items"]]
    # RLS direkt: ccm_app sieht ohne passenden Mandanten nichts
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (b["org"],))
        for t in ("collab_comments", "collab_activity", "notifications", "approval_requests", "collab_drafts", "collab_items",
                  "collab_stars", "collab_snoozes", "notification_prefs"):
            assert app.execute(f"SELECT count(*) AS n FROM ccm.{t} WHERE org_id = %s", (a["org"],)).fetchone()["n"] == 0
        with pytest.raises(Exception):
            app.execute("SELECT ccm.collab_approval_request(%s,%s,%s,%s,'{}',NULL,NULL)",
                        (a["org"], a["user"], md["message_id"], str(uuid.uuid4())))
        assert app.execute("SELECT * FROM ccm.collab_members(%s)", (a["org"],)).fetchall() == []


# ------------------------------------------------------------------ Gemeinsame Entwürfe
def test_draft_share_and_soft_lock(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    v = member(su, a, "viewer")
    cv = api(v, "viewer")
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    mid = m["message_id"]
    lan = member(su, a, "sender", "Lan")
    cl = api(lan, "sender")
    d = cm.get(f"/api/collab/drafts/{mid}").json()
    assert d["shared"] is False and d["user_ids"] == [] and d["can_edit"] is False and d["lock"] is None
    assert cm.post(f"/api/collab/drafts/{mid}/lock", json={}).json()["error"] == "draft_not_shared"
    share = f"/api/collab/drafts/{mid}/share"
    assert cm.put(share, json={"user_ids": [str(mai["user"])]}).status_code == 403     # nur Erstellerin/Inhaber
    assert cv.put(share, json={"user_ids": []}).status_code == 403
    assert ca.put(share, json={}).status_code == 422
    assert ca.put(share, json={"shared": True}).status_code == 422
    assert ca.put(share, json={"user_ids": ["x"]}).status_code == 422
    r = ca.put(share, json={"user_ids": [str(uuid.uuid4())]})
    assert r.status_code == 422 and r.json()["details"]["fields"]["user_ids"] == "not_a_member"
    r = ca.put(share, json={"user_ids": [str(mai["user"]), str(a["user"])]})            # Erstellerin wird nicht gespeichert
    assert r.json()["shared"] is True and r.json()["user_ids"] == [str(mai["user"])]
    assert r.json()["shared_with"][0]["display_name"] == "Mai" and r.json()["shared_by"]["user_id"] == str(a["user"])
    lst = cm.get("/api/collab/drafts").json()
    assert [x["id"] for x in lst["items"]] == [mid] and lst["next_cursor"] is None
    assert {"id", "name", "display_name", "updated_at"} <= set(lst["items"][0])
    assert [x["id"] for x in ca.get("/api/collab/drafts").json()["items"]] == [mid]   # von mir geteilt
    assert cl.get("/api/collab/drafts").json()["items"] == []                          # nicht mit Lan geteilt
    assert cl.post(f"/api/collab/drafts/{mid}/lock", json={}).json()["error"] == "draft_not_shared"
    assert cl.get(f"/api/collab/drafts/{mid}").json()["can_edit"] is False
    # Mai sperrt (bearbeitet), Inhaberin sieht die Sperre
    r = cm.post(f"/api/collab/drafts/{mid}/lock", json={})
    assert r.status_code == 200 and r.json()["lock"]["mine"] is True and r.json()["can_edit"] is True
    first = r.json()["lock"]["acquired_at"]
    assert cm.post(f"/api/collab/drafts/{mid}/lock", json={}).json()["lock"]["acquired_at"] == first   # Lebenszeichen
    r = ca.post(f"/api/collab/drafts/{mid}/lock", json={})
    assert r.status_code == 409 and r.json()["error"] == "draft_locked"
    assert r.json()["details"]["lock"]["user"]["display_name"] == "Mai"
    d = ca.get(f"/api/collab/drafts/{mid}").json()
    assert d["lock"]["user"]["display_name"] == "Mai" and d["lock"]["mine"] is False and d["can_edit"] is False
    assert cv.post(f"/api/collab/drafts/{mid}/lock", json={}).status_code == 403
    # abgelaufene Sperre gilt nicht mehr
    su.execute("UPDATE ccm.collab_drafts SET lock_expires_at = now() - interval '1 second' WHERE message_id = %s", (mid,))
    assert ca.get(f"/api/collab/drafts/{mid}").json()["lock"] is None
    assert ca.post(f"/api/collab/drafts/{mid}/lock", json={}).json()["lock"]["mine"] is True
    # Übernahme mit force (protokolliert im Verlauf)
    assert cm.post(f"/api/collab/drafts/{mid}/lock", json={}).status_code == 409
    assert cm.post(f"/api/collab/drafts/{mid}/lock", json={"force": True}).json()["lock"]["mine"] is True
    assert "draft_lock_taken" in [x["type"] for x in ca.get(item_url("message", mid, "/timeline")).json()["items"]]
    # Freigeben der Sperre nur durch die Haltende
    assert ca.delete(f"/api/collab/drafts/{mid}/lock").json()["lock"]["user"]["display_name"] == "Mai"
    assert cm.delete(f"/api/collab/drafts/{mid}/lock").json()["lock"] is None
    # Polling sieht die Änderung
    ch = cm.get("/api/collab/changes").json()
    assert ch["reset"] is True and ch["items"] == [] and ch["poll_after_s"] == 15
    ch2 = cm.get("/api/collab/changes", params={"since": ch["cursor"]}).json()
    assert ch2["reset"] is False and mid in [x["message_id"] for x in ch2["drafts"]]
    assert cm.get("/api/collab/changes?since=gestern").status_code == 422


@needs_patch
def test_draft_coediting_with_patch(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    mid = m["message_id"]
    r = cm.patch(f"/api/messages/{mid}", json={"version": m["version"], "subject": "fremd"})
    assert r.status_code == 403 and r.json()["error"] == "draft_not_shared"
    lan = member(su, a, "sender", "Lan")
    ca.put(f"/api/collab/drafts/{mid}/share", json={"user_ids": [str(mai["user"])]})
    assert api(lan, "sender").patch(f"/api/messages/{mid}", json={"version": m["version"], "subject": "x"}).json()["error"] == \
        "draft_not_shared"
    cm = api(mai, "sender")
    r = cm.patch(f"/api/messages/{mid}", json={"version": m["version"], "subject": "von Mai"})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert ca.get(f"/api/collab/drafts/{mid}").json()["last_edited_by"]["display_name"] == "Mai"
    # gleichzeitige Bearbeitung mit altem Stand -> Versionskonflikt
    r = ca.patch(f"/api/messages/{mid}", json={"version": 1, "subject": "überschreiben"})
    assert r.status_code == 409 and r.json()["error"] == "version_conflict"
    # weiche Sperre schützt zusätzlich
    cm.post(f"/api/collab/drafts/{mid}/lock", json={})
    r = ca.patch(f"/api/messages/{mid}", json={"version": 2, "subject": "Inhaberin"})
    assert r.status_code == 409 and r.json()["error"] == "draft_locked"
    assert cm.patch(f"/api/messages/{mid}", json={"version": 2, "subject": "Mai 2"}).status_code == 200
    cm.delete(f"/api/collab/drafts/{mid}/lock")
    r = ca.patch(f"/api/messages/{mid}", json={"version": 3, "subject": "Inhaberin"})
    assert r.status_code == 200
    assert ca.get(f"/api/collab/drafts/{mid}").json()["last_edited_by"]["user_id"] == str(a["user"])


# ------------------------------------------------------------------ Freigaberegeln (SQL)
def test_approval_rules(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    ext, conf = ready_draft(cm, su, a, "kunde@ext.test")
    intern, _ = ready_draft(cm, su, a, f"kollegin@{a['org']}.test")

    def rule(user, mid):
        return su.execute("SELECT ccm.collab_approval_rule(%s,%s,%s) AS r", (a["org"], user, mid)).fetchone()["r"]
    assert rule(mai["user"], ext["message_id"]) is None                                     # keine Einstellung
    settings(su, a, "all_external")
    assert rule(mai["user"], ext["message_id"]) == "all_external"
    assert rule(mai["user"], intern["message_id"]) is None
    assert rule(a["user"], ext["message_id"]) is None                                       # Freigebende ausgenommen
    settings(su, a, "all_external", exempt=False)
    assert rule(a["user"], ext["message_id"]) == "all_external"
    settings(su, a, "role_sender")
    assert rule(mai["user"], intern["message_id"]) == "role_sender" and rule(a["user"], intern["message_id"]) is None
    settings(su, a, "role_sender", approvers=[mai["user"]])                                 # Mai ist selbst Freigebende
    assert rule(mai["user"], intern["message_id"]) is None
    settings(su, a, "marketing_only")
    assert rule(mai["user"], ext["message_id"]) is None
    ind = cm.post("/api/messages", json={"mode": "individual"}).json()
    assert rule(mai["user"], ind["message_id"]) == "marketing_only"
    assert cm.get(f"/api/collab/drafts/{ind['message_id']}").json()["approval_required"] == "marketing_only"
    # Einstellungen über die API
    assert ca.put("/api/collab/settings", json={"require_approval_for": "sometimes"}).status_code == 422
    assert ca.put("/api/collab/settings", json={"approver_ids": [str(uuid.uuid4())]}).json()["details"]["fields"]["approver_ids"] == "not_a_member"
    r = ca.put("/api/collab/settings", json={"require_approval_for": "role_sender", "approver_ids": [str(mai["user"])],
                                             "approvers_exempt": True})
    assert r.status_code == 200 and r.json()["approver_ids"] == [str(mai["user"])]
    assert {x["display_name"] for x in r.json()["approvers"]} >= {"Mai"}
    s = cm.get("/api/collab/settings").json()
    assert s["me_is_approver"] is True and s["applies_to_me"] == "never" and s["realtime"]["mode"] == "polling"
    ca.put("/api/collab/settings", json={"approver_ids": []})
    assert cm.get("/api/collab/settings").json()["applies_to_me"] == "always"


# ------------------------------------------------------------------ Freigabekern ohne Patch (SQL-Anfrage -> API-Entscheidung)
def test_approval_core_approve_reject_stale(api, orgs, su):
    a, _ = orgs
    settings(su, a, "role_sender")
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    lan = member(su, a, "sender", "Lan")
    cl = api(lan, "sender")
    m, conf = ready_draft(cm, su, a)
    r, key = sql_request(su, a, mai["user"], m["message_id"], conf)
    assert r["required"] is True and r["status"] == "pending" and r["rule"] == "role_sender"
    aid = str(r["approval_id"])
    r2, _ = sql_request(su, a, mai["user"], m["message_id"], conf, key)                     # gleicher Schlüssel = gleiche Anfrage
    assert r2["replay"] is True and str(r2["approval_id"]) == aid
    with pytest.raises(Exception) as e:
        sql_request(su, a, mai["user"], m["message_id"], conf)                               # zweite offene Anfrage
    assert "approval_pending" in str(e.value)
    assert [n["kind"] for n in notes(su, a["user"])] == ["approval_request"]
    assert notes(su, mai["user"]) == []
    # Listen und Rechte
    todo = ca.get("/api/collab/approvals?scope=to_decide").json()["items"]
    assert [x["approval_id"] for x in todo] == [aid] and todo[0]["can_decide"] and todo[0]["still_valid"] is True
    assert todo[0]["message"]["subject"] == "Angebot" and todo[0]["confirm"]["recipient_count"] == 1
    assert cm.get("/api/collab/approvals?scope=mine").json()["items"][0]["can_withdraw"] is True
    assert cm.get("/api/collab/approvals?scope=to_decide").status_code == 403
    assert cm.post(f"/api/collab/approvals/{aid}/approve", json={}).status_code == 403             # eigene Anfrage, kein Recht
    assert cl.post(f"/api/collab/approvals/{aid}/approve", json={}).status_code == 403
    assert cl.post(f"/api/collab/approvals/{aid}/withdraw").status_code == 403
    assert ca.get("/api/collab/summary").json()["approvals_to_decide"] == 1
    assert cm.get("/api/collab/summary").json()["my_approvals_pending"] == 1
    st = cm.get(item_url("message", m["message_id"])).json()
    assert st["approval"]["approval_id"] == aid and st["approval"]["status"] == "pending" and st["approval"]["approver_id"] is None
    # Freigeben -> Job in der Warteschlange, ursprünglicher Schlüssel, im Namen der Anfragenden
    r = ca.post(f"/api/collab/approvals/{aid}/approve", json={"comment": "passt"})
    assert r.status_code == 200, r.text
    x = r.json()
    assert x["status"] == "approved" and x["result_state"] == "queued" and x["decision_comment"] == "passt" and x["executed_at"]
    row = su.execute("SELECT state, idempotency_key, queued_by FROM ccm.messages WHERE message_id = %s", (m["message_id"],)).fetchone()
    assert row["state"] == "queued" and str(row["idempotency_key"]) == key and row["queued_by"] == mai["user"]
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 1
    assert [n["data"]["decision"] for n in notes(su, mai["user"], "approval_decision")] == ["approved"]
    st = cm.get(item_url("message", m["message_id"])).json()["approval"]
    assert st["status"] == "approved" and st["approver_id"] == str(a["user"])
    assert ca.post(f"/api/collab/approvals/{aid}/approve", json={}).json()["error"] == "approval_not_pending"
    types = [t["type"] for t in ca.get(item_url("message", m["message_id"], "/timeline")).json()["items"]]
    assert {"mail_queued", "approval_approved", "approval_requested", "draft_created"} <= set(types)
    acts = {r["action"] for r in su.execute("SELECT action FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall()}
    assert {"approval.requested", "approval.approved", "message.queued"} <= acts

    # Ablehnen (Kommentar Pflicht), danach gleicher Schlüssel geschlossen, neuer Schlüssel = neue Anfrage
    m2, conf2 = ready_draft(cm, su, a, subject="Zweites")
    r, key2 = sql_request(su, a, mai["user"], m2["message_id"], conf2)
    aid2 = str(r["approval_id"])
    assert ca.post(f"/api/collab/approvals/{aid2}/reject", json={}).status_code == 422
    assert ca.post(f"/api/collab/approvals/{aid2}/reject", json={"comment": "x\x01"}).status_code == 422
    r = ca.post(f"/api/collab/approvals/{aid2}/reject", json={"comment": "Bitte Preis ergänzen"})
    assert r.json()["status"] == "rejected" and r.json()["decision_comment"] == "Bitte Preis ergänzen"
    assert notes(su, mai["user"], "approval_decision")[-1]["data"]["decision"] == "rejected"
    with pytest.raises(Exception) as e:
        sql_request(su, a, mai["user"], m2["message_id"], conf2, key2)
    assert "approval_closed" in str(e.value)
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (m2["message_id"],)).fetchone()["state"] == "draft"

    # Inhalt am Versionszähler vorbei geändert -> Hash weicht ab -> 409 approval_stale, Anfrage abgebrochen
    r, _ = sql_request(su, a, mai["user"], m2["message_id"], conf2)
    aid3 = str(r["approval_id"])
    su.execute("UPDATE ccm.messages SET body_html = '<p>anders</p>' WHERE message_id = %s", (m2["message_id"],))
    assert ca.get(f"/api/collab/approvals/{aid3}").json()["still_valid"] is False
    r = ca.post(f"/api/collab/approvals/{aid3}/approve", json={})
    assert r.status_code == 409 and r.json()["error"] == "approval_stale"
    a3 = ca.get(f"/api/collab/approvals/{aid3}").json()
    assert a3["status"] == "cancelled" and a3["cancel_reason"] == "edited"
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (m2["message_id"],)).fetchone()["state"] == "draft"

    # Zurückziehen
    r, _ = sql_request(su, a, mai["user"], m2["message_id"], dict(conf2, version=conf2["version"]))
    aid4 = str(r["approval_id"])
    assert cm.post(f"/api/collab/approvals/{aid4}/withdraw").json()["status"] == "withdrawn"
    assert cm.post(f"/api/collab/approvals/{aid4}/withdraw").status_code == 409


def test_approval_blocked_at_decision_stays_pending(api, orgs, su):
    a, _ = orgs
    settings(su, a, "role_sender")
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    m, conf = ready_draft(cm, su, a)
    r, _ = sql_request(su, a, mai["user"], m["message_id"], conf)
    aid = str(r["approval_id"])
    # Versand inzwischen gesperrt -> 422/403 bei der Entscheidung, Anfrage bleibt offen
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (a["org"],))
    r = ca.post(f"/api/collab/approvals/{aid}/approve", json={})
    assert r.status_code == 422 and r.json()["error"] == "send_blocked"
    assert ca.get(f"/api/collab/approvals/{aid}").json()["status"] == "pending"
    su.execute("UPDATE ccm.orgs SET sending_mode = 'internal_only' WHERE org_id = %s", (a["org"],))
    # Anfragende verliert das Senderecht -> Prüfung im Namen der Anfragenden blockiert
    su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE user_id = %s", (mai["user"],))
    r = ca.post(f"/api/collab/approvals/{aid}/approve", json={})
    assert r.status_code == 422 and "permission_missing" in [b["code"] for b in r.json()["details"]["blockers"]]
    su.execute("UPDATE ccm.memberships SET role = 'sender' WHERE user_id = %s", (mai["user"],))
    assert ca.post(f"/api/collab/approvals/{aid}/approve", json={}).json()["status"] == "approved"


# ------------------------------------------------------------------ Freigabe über /send (Patch)
@needs_patch
def test_send_requires_approval_end_to_end(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    ca.put("/api/collab/settings", json={"require_approval_for": "role_sender"})
    m, conf = ready_draft(cm, su, a)
    key = str(uuid.uuid4())
    r = send(cm, m["message_id"], conf, key)
    assert r.status_code == 202 and r.json()["status"] == "approval_pending", r.text
    aid = r.json()["approval_id"]
    assert r.json()["rule"] == "role_sender" and r.json()["replay"] is False
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (m["message_id"],)).fetchone()["state"] == "draft"
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 0
    r = send(cm, m["message_id"], conf, key)                                                  # Wiederholung
    assert r.status_code == 202 and r.json()["approval_id"] == aid and r.json()["replay"] is True
    r = send(cm, m["message_id"], conf)                                                       # anderer Schlüssel
    assert r.status_code == 409 and r.json()["error"] == "approval_pending" and r.json()["details"]["approval_id"] == aid
    # geplanter Versand mit Freigabe: noch nicht unterstützt
    from datetime import datetime, timedelta, timezone
    when = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
    r = cm.post(f"/api/messages/{m['message_id']}/schedule", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"send_at": when, "confirm": conf})
    assert r.status_code == 409 and r.json()["error"] == "approval_required"
    # Freigeben -> Job in der Warteschlange mit dem ursprünglichen Schlüssel
    r = ca.post(f"/api/collab/approvals/{aid}/approve", json={})
    assert r.status_code == 200 and r.json()["result_state"] == "queued"
    row = su.execute("SELECT state, idempotency_key FROM ccm.messages WHERE message_id = %s", (m["message_id"],)).fetchone()
    assert row["state"] == "queued" and str(row["idempotency_key"]) == key
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s AND status = 'queued'",
                      (m["message_id"],)).fetchone()["n"] == 1
    # erneute ursprüngliche Anfrage: Wiederholung, kein zweiter Job
    r = send(cm, m["message_id"], conf, key)
    assert r.status_code == 202 and r.json()["state"] == "queued"
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 1
    # Inhaberin (Freigebende) sendet ohne Freigabe
    mo, confo = ready_draft(ca, su, a, subject="Direkt")
    r = send(ca, mo["message_id"], confo)
    assert r.status_code == 202 and r.json()["state"] == "queued"


@needs_patch
def test_send_approval_cancelled_by_edit_and_reject(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    settings(su, a, "role_sender")
    m, conf = ready_draft(cm, su, a)
    aid = send(cm, m["message_id"], conf).json()["approval_id"]
    # Bearbeiten nach der Anfrage bricht die Freigabe ab
    r = cm.patch(f"/api/messages/{m['message_id']}", json={"version": conf["version"], "subject": "Angebot neu"})
    assert r.status_code == 200
    x = ca.get(f"/api/collab/approvals/{aid}").json()
    assert x["status"] == "cancelled" and x["cancel_reason"] == "edited"
    r = ca.post(f"/api/collab/approvals/{aid}/approve", json={})
    assert r.status_code == 409 and r.json()["error"] == "approval_not_pending"
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (m["message_id"],)).fetchone()["state"] == "draft"
    tl = [t["type"] for t in ca.get(item_url("message", m["message_id"], "/timeline")).json()["items"]]
    assert "approval_cancelled" in tl
    # neue Anfrage mit neuer Version, Ablehnung
    chk = cm.post(f"/api/messages/{m['message_id']}/check").json()
    conf2 = dict(conf, version=chk["version"])
    r = send(cm, m["message_id"], conf2)
    assert r.status_code == 202
    aid2 = r.json()["approval_id"]
    assert aid2 != aid
    r = ca.post(f"/api/collab/approvals/{aid2}/reject", json={"comment": "Nicht so"})
    assert r.json()["status"] == "rejected"
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 0
    # Papierkorb bricht offene Anfrage ab
    aid3 = send(cm, m["message_id"], conf2).json()["approval_id"]
    assert cm.post(f"/api/mailbox/messages/{m['message_id']}/trash").status_code == 200
    x = ca.get(f"/api/collab/approvals/{aid3}").json()
    assert x["status"] == "cancelled" and x["cancel_reason"] == "trashed"


# ------------------------------------------------------------------ Aufräumen (Worker)
def test_housekeeping_removes_orphans_and_old_notifications(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    ca.post(item_url("message", m["message_id"], "/comments"), json={"body": f"@[{mai['user']}] bitte"})
    ca.put(item_url("message", m["message_id"], "/status"), json={"status": "in_progress"})
    keep = conversation(su, a)
    ca.post(item_url("conversation", keep, "/comments"), json={"body": "bleibt"})
    gone = conversation(su, a, "Weg")
    ca.put(item_url("conversation", gone, "/star"), json={"starred": True})
    su.execute("""INSERT INTO ccm.collab_snoozes(org_id, user_id, item_kind, item_id, snoozed_until)
                  VALUES (%s,%s,'conversation',%s, now() + interval '1 day')""", (a["org"], a["user"], gone))
    su.execute("DELETE FROM ccm.inbound_messages WHERE conversation_id = %s", (gone,))
    su.execute("DELETE FROM ccm.conversations WHERE conversation_id = %s", (gone,))
    assert ca.delete(f"/api/messages/{m['message_id']}").status_code == 204          # Entwurf gelöscht -> verwaist
    su.execute("""INSERT INTO ccm.notifications(org_id, user_id, kind, item_kind, item_id, created_at, read_at)
                  VALUES (%s,%s,'mention','conversation',%s, now() - interval '100 days', now() - interval '95 days')""",
               (a["org"], mai["user"], keep))
    with connect("ccm_worker") as w:
        n = w.execute("SELECT ccm.collab_housekeeping() AS n").fetchone()["n"]
    assert n >= 4
    for t in ("collab_comments", "collab_items", "collab_activity", "notifications"):
        assert su.execute(f"SELECT count(*) AS n FROM ccm.{t} WHERE item_id = %s", (m["message_id"],)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.collab_comments WHERE item_id = %s", (keep,)).fetchone()["n"] == 1
    for t in ("collab_stars", "collab_snoozes"):
        assert su.execute(f"SELECT count(*) AS n FROM ccm.{t} WHERE item_id = %s", (gone,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.notifications WHERE user_id = %s", (mai["user"],)).fetchone()["n"] == 0
    from ccm import w_collab
    assert w_collab.ROUNDS == [w_collab.housekeeping_round, w_collab.unsnooze_round]
    with connect("ccm_app") as app:                                                    # API darf nicht aufräumen
        with pytest.raises(Exception):
            app.execute("SELECT ccm.collab_housekeeping()")


# ------------------------------------------------------------------ Markdown-lite (ohne DB)
def test_render_comment_unit():
    from ccm.r_collab import render_comment
    uid = str(uuid.uuid4())
    h = render_comment('a **b** <img src=x onerror=alert(1)> "q" @[' + uid + "]\n\nzweiter", {uid: "<Mai>"})
    assert "<img" not in h and "&lt;img" in h
    assert "&lt;Mai&gt;" in h and "<p>zweiter</p>" in h and "<strong>b</strong>" in h
    assert render_comment("[x](javascript:alert(1))", {}).count("<a") == 0
    assert "<a" not in render_comment("[x](data:text/html,1)", {})
    assert render_comment("", {}) == ""


# ------------------------------------------------------------------ Lesemodell Unterhaltung: Stern, Schlagwörter, Zurückstellen
def test_conversation_read_model_star_tags_snooze(api, orgs, su):
    a, _ = orgs
    cid = conversation(su, a)
    cid2 = conversation(su, a, "Zweite")
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    v = member(su, a, "viewer")
    cv = api(v, "viewer")
    st = ca.get(item_url("conversation", cid)).json()
    assert {k: st[k] for k in ("starred", "tags", "snoozed_until", "assignee_id", "state", "approval")} == \
        {"starred": False, "tags": [], "snoozed_until": None, "assignee_id": None, "state": "open", "approval": None}
    # Stern je Person
    assert ca.put(item_url("conversation", cid, "/star"), json={"starred": True}).json()["starred"] is True
    assert cm.get(item_url("conversation", cid)).json()["starred"] is False
    assert [x["item_id"] for x in ca.get("/api/collab/items?starred=true").json()["items"]] == [cid]
    assert cm.get("/api/collab/items?starred=true").json()["items"] == []
    assert ca.put(item_url("conversation", cid, "/star"), json={}).status_code == 422
    # Schlagwörter der Organisation (collab.assign), Verlauf
    r = cm.put(item_url("conversation", cid, "/tags"), json={"tags": ["VIP", " Rechnung ", "vip"]})
    assert r.status_code == 200 and r.json()["tags"] == ["VIP", "Rechnung"]
    assert ca.get(item_url("conversation", cid)).json()["tags"] == ["VIP", "Rechnung"]
    assert cv.put(item_url("conversation", cid, "/tags"), json={"tags": []}).status_code == 403
    for bad in ("x", ["a,b"], [""], ["x" * 41], [1], ["t"] * 0 + [f"t{i}" for i in range(21)]):
        assert ca.put(item_url("conversation", cid, "/tags"), json={"tags": bad}).status_code == 422
    assert [x["item_id"] for x in ca.get("/api/collab/items?tag=VIP").json()["items"]] == [cid]
    tl = ca.get(item_url("conversation", cid, "/history")).json()["items"]
    assert tl[0]["action"] == "tags" and tl[0]["data"] == {"added": ["VIP", "Rechnung"], "removed": []}
    # Zurückstellen je Person; ausgeblendet aus der eigenen Liste, Worker hebt abgelaufene auf
    from datetime import datetime, timedelta, timezone
    until = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0).isoformat()
    r = cm.put(item_url("conversation", cid, "/snooze"), json={"snoozed_until": until})
    assert r.status_code == 200 and r.json()["snoozed_until"]
    assert ca.get(item_url("conversation", cid)).json()["snoozed_until"] is None
    assert [x["item_id"] for x in cm.get("/api/collab/items").json()["items"]] == [cid2]
    assert [x["item_id"] for x in cm.get("/api/collab/items?snoozed=only").json()["items"]] == [cid]
    assert len(cm.get("/api/collab/items?snoozed=include").json()["items"]) == 2
    assert len(ca.get("/api/collab/items").json()["items"]) == 2
    assert cv.put(item_url("conversation", cid2, "/snooze"), json={"snoozed_until": until}).status_code == 200
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    for bad in (past, "morgen", "2026-01-01T10:00:00", (datetime.now(timezone.utc) + timedelta(days=400)).isoformat()):
        assert cm.put(item_url("conversation", cid, "/snooze"), json={"snoozed_until": bad}).status_code == 422
    assert cm.put(item_url("conversation", cid, "/snooze"), json={}).status_code == 422
    su.execute("UPDATE ccm.collab_snoozes SET snoozed_until = now() - interval '1 second' WHERE item_id = %s", (cid,))
    assert cm.get(item_url("conversation", cid)).json()["snoozed_until"] is None       # gilt ab Ablauf nicht mehr
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.collab_unsnooze() AS n").fetchone()["n"] == 1
    assert su.execute("SELECT count(*) AS n FROM ccm.collab_snoozes WHERE item_id = %s", (cid,)).fetchone()["n"] == 0
    r = cv.put(item_url("conversation", cid2, "/snooze"), json={"snoozed_until": None})
    assert r.json()["snoozed_until"] is None
    from ccm import w_collab
    assert w_collab.unsnooze_round(force=True) == 0
    # nur Unterhaltungen
    m = ca.post("/api/messages", json={"mode": "conversation"}).json()
    for p, body in (("/star", {"starred": True}), ("/tags", {"tags": ["a"]}), ("/snooze", {"snoozed_until": until})):
        assert ca.put(item_url("message", m["message_id"], p), json=body).json()["details"]["fields"]["kind"] == "conversation_only"


# ------------------------------------------------------------------ Kommentare mit mentions[] (Lovable)
def test_comment_mentions_list(api, orgs, su):
    a, b = orgs
    cid = conversation(su, a)
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    r = ca.post(item_url("conversation", cid, "/comments"), json={"body": "Hallo @Mai bitte", "mentions": [str(mai["user"])]})
    assert r.status_code == 201 and r.json()["mentions"] == [str(mai["user"])] and r.json()["notified"] == 1
    assert r.json()["body"] == "Hallo @Mai bitte" and "<span" not in r.json()["body_html"]
    assert len(notes(su, mai["user"], "mention")) == 1
    for bad in ([str(b["user"])], ["kein-uuid"], "x"):
        r = ca.post(item_url("conversation", cid, "/comments"), json={"body": "x", "mentions": bad})
        assert r.status_code == 422
    r = ca.post(item_url("conversation", cid, "/comments"), json={"body": "x", "mentions": [str(b["user"])]})
    assert r.json()["details"]["invalid_mentions"] == [str(b["user"])]


# ------------------------------------------------------------------ Freigabe anfragen (POST …/approval {approver_id, note})
def test_approval_request_endpoint(api, orgs, su):
    a, _ = orgs
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    lan = member(su, a, "admin", "Lan")
    cl = api(lan, "admin")
    other = member(su, a, "sender", "Tuan")
    v = member(su, a, "viewer")
    m, conf = ready_draft(cm, su, a)
    url = item_url("message", m["message_id"], "/approval")
    assert api(v, "viewer").post(url, json={}).status_code == 403
    assert cm.post(url, json={"approver_id": str(other["user"])}).json()["details"]["fields"]["approver_id"] == "not_an_approver"
    assert cm.post(url, json={"approver_id": str(mai["user"])}).status_code == 422
    assert cm.post(url, json={"note": "x\x01"}).status_code == 422
    assert cm.post(url, json={}, headers={"Idempotency-Key": "nope"}).status_code == 422
    key = str(uuid.uuid4())
    r = cm.post(url, json={"approver_id": str(lan["user"]), "note": "Bitte bis Freitag"}, headers={"Idempotency-Key": key})
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["status"] == "pending" and x["rule"] == "requested" and x["approver_id"] == str(lan["user"])
    assert x["note"] == "Bitte bis Freitag" and x["requested_approver"]["display_name"] == "Lan"
    assert cm.post(url, json={"approver_id": str(lan["user"])}, headers={"Idempotency-Key": key}).json()["approval_id"] == \
        x["approval_id"]                                                                    # gleiche Anfrage
    r = cm.post(url, json={})
    assert r.status_code == 409 and r.json()["error"] == "approval_pending"
    # nur die gewünschte Person wird benachrichtigt, entscheiden dürfen alle Freigebenden
    assert [n["kind"] for n in notes(su, lan["user"])] == ["approval_request"] and notes(su, a["user"]) == []
    st = cm.get(item_url("message", m["message_id"])).json()["approval"]
    assert st == {**st, "status": "pending", "approver_id": str(lan["user"]), "note": "Bitte bis Freitag"}
    r = cl.post(f"/api/collab/approvals/{x['approval_id']}/approve", json={})
    assert r.status_code == 200 and r.json()["result_state"] == "queued"
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 1
    st = cm.get(item_url("message", m["message_id"])).json()["approval"]
    assert st["status"] == "approved" and st["approver_id"] == str(lan["user"])
    assert cm.post(url, json={}).json()["error"] == "not_a_draft"
    # Ablehnung sichtbar im Lesemodell, abgebrochene Anfrage = keine
    m2, _ = ready_draft(cm, su, a, subject="Zwei")
    url2 = item_url("message", m2["message_id"], "/approval")
    aid = cm.post(url2, json={}).json()["approval_id"]
    assert len(notes(su, a["user"], "approval_request")) == 1                               # ohne Wunsch: alle Freigebenden
    ca.post(f"/api/collab/approvals/{aid}/reject", json={"comment": "nein"})
    st = cm.get(item_url("message", m2["message_id"])).json()["approval"]
    assert st["status"] == "rejected" and st["approver_id"] == str(a["user"])
    aid = cm.post(url2, json={}).json()["approval_id"]
    cm.post(f"/api/collab/approvals/{aid}/withdraw")
    assert cm.get(item_url("message", m2["message_id"])).json()["approval"] is None
    # Blocker der Vorabprüfung -> 422
    m3 = cm.post("/api/messages", json={"mode": "conversation"}).json()
    assert cm.post(item_url("message", m3["message_id"], "/approval"), json={}).json()["error"] == "send_blocked"


# ------------------------------------------------------------------ Benachrichtigungseinstellungen
def test_notification_prefs(api, orgs, su):
    a, _ = orgs
    cid = conversation(su, a)
    ca = api(a)
    mai = member(su, a, "sender", "Mai")
    cm = api(mai, "sender")
    p = cm.get("/api/collab/notification-prefs").json()
    assert {k: p[k] for k in ("new_mail", "mentions", "assignments", "campaign_done", "digest")} == \
        {"new_mail": True, "mentions": True, "assignments": True, "campaign_done": True, "digest": False}
    assert cm.put("/api/collab/notification-prefs", json={"mentions": "nein"}).status_code == 422
    assert cm.put("/api/collab/notification-prefs", json={}).status_code == 422
    p = cm.put("/api/collab/notification-prefs", json={"mentions": False, "digest": True}).json()
    assert p["mentions"] is False and p["digest"] is True and p["assignments"] is True
    assert ca.get("/api/collab/notification-prefs").json()["mentions"] is True                # je Person
    ca.post(item_url("conversation", cid, "/comments"), json={"body": f"@[{mai['user']}]"})
    assert notes(su, mai["user"], "mention") == []
    ca.put(item_url("conversation", cid, "/assignment"), json={"assignee_id": str(mai["user"])})
    assert len(notes(su, mai["user"], "assignment")) == 1
    cm.put("/api/collab/notification-prefs", json={"assignments": False})
    ca.put(item_url("conversation", cid, "/state"), json={"state": "done"})
    assert notes(su, mai["user"], "status_change") == []
