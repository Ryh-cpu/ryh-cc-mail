"""Strang Nachrichten-Extras: Versandart wechseln, Optionen, Senden rückgängig, geplante Nachrichten, Vertretung, EML, ICS,
Kontaktnotizen/-verlauf. Pflicht: Mandantentrennung, Rechte je Rolle, Eingabeprüfung, Kernabläufe.
Resend wird nie aufgerufen (Worker-Haken werden direkt mit einem Payload-Wörterbuch geprüft)."""
from __future__ import annotations

import base64
import email
import hashlib
import inspect
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from email import policy

import psycopg
import pytest

from .conftest import add_test_recipient, connect, contact

os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())

T0 = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
STAMP = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Nach jedem Test alle Mandanten sperren: offene Jobs werden von späteren claim_jobs-Aufrufen nie vergeben."""
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


# ------------------------------------------------------------------ Hilfen
def as_app(org: str | None):
    c = connect("ccm_app")
    if org:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return c


def as_worker(org: str):
    w = connect("ccm_worker")
    w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return w


def user(su, o, role="sender", email_=None) -> dict:
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, %s) RETURNING user_id""",
                     (f"sub-x-{uuid.uuid4()}", email_ or f"x-{uuid.uuid4().hex[:6]}@elsewhere.test",
                      f"User {role}")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (o["org"], uid, role))
    return {"org": o["org"], "user": uid, "sender": o["sender"]}


def domain(o) -> str:
    return f"notify.{o['org']}.test"


def draft(su, o, mode="individual", contacts=(), to=(), cc=(), bcc=(), by=None, body="<p>Hi {{first_name}}</p>"):
    return su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                                  recipient_contact_ids, to_addrs, cc_addrs, bcc_addrs)
                         VALUES (%s,%s,%s,'regular',true,'Hello',%s,%s,%s,%s,%s) RETURNING message_id, version""",
                      (o["org"], by or o["user"], mode, body, list(contacts), json.dumps([{"email": e} for e in to]),
                       json.dumps([{"email": e} for e in cc]), json.dumps([{"email": e} for e in bcc]))).fetchone()


def enqueue(c, o, m, n, idem=None, by=None, version=None):
    return c.execute("SELECT ccm.msgx_enqueue(%s,%s,%s,%s,%s,%s,'regular',%s,NULL) AS r",
                     (o["org"], by or o["user"], m["message_id"], idem or uuid.uuid4(), version or m["version"], n,
                      b"fp")).fetchone()["r"]


def claim(mid) -> list[dict]:
    with connect("ccm_worker") as w:
        return [j for j in w.execute("SELECT * FROM ccm.claim_jobs(100, '1 minute')").fetchall() if j["message_id"] == mid]


def used_today(org: str) -> int:
    with as_app(org) as c:
        return c.execute("SELECT used_today FROM ccm.effective_limits(%s)", (org,)).fetchone()["used_today"]


def ready_contact(su, o, email_="lan@ext.test", relationship="member"):
    cid = contact(su, o["org"], email_, relationship)
    add_test_recipient(su, o["org"], email_)
    return cid


def sent_message(su, o, subject="Sent one", atts=(), to="x@ext.test", contact_id=None):
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, body_html, to_addrs, sender_id,
                                                 queued_at)
                        VALUES (%s,%s,'conversation','regular','sent',%s,'<p>Body text</p>',%s,%s, now()) RETURNING message_id""",
                     (o["org"], o["user"], subject, json.dumps([{"email": to, "name": "X"}]), o["sender"])).fetchone()["message_id"]
    jid = su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, status, provider_email_id, sent_at)
                        VALUES (%s,%s,'conversation','sent',%s, now()) RETURNING job_id""", (o["org"], mid, uuid.uuid4().hex)).fetchone()["job_id"]
    su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, status, contact_id)
                  VALUES (%s,%s,%s,%s,%s,'to','delivered',%s)""", (o["org"], mid, jid, to, to, contact_id))
    for i, a in enumerate(atts):
        su.execute("INSERT INTO ccm.message_attachments(org_id, message_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                   (o["org"], mid, a, i))
    return mid, jid


def att(su, o, direction="out", filename="a.pdf", data=b"%PDF-1.4 test", status="clean", ctype="application/pdf"):
    return su.execute("""INSERT INTO ccm.attachments(org_id, direction, filename, content_type, size, sha256, scan_status, data)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING attachment_id""",
                      (o["org"], direction, filename, ctype, len(data), hashlib.sha256(data).digest(), status, data)).fetchone()["attachment_id"]


def second_sender_identity(su, o, local="vorstand", name="Vorstand"):
    return su.execute("""INSERT INTO ccm.sender_identities(org_id, from_name, from_email, domain, provider_team, domain_status,
                                                           api_key_enc, is_default)
                         VALUES (%s,%s,%s,%s,'t','verified','\\x01',false) RETURNING sender_id""",
                      (o["org"], name, f"{local}@{domain(o)}", domain(o))).fetchone()["sender_id"]


def audit_actions(su, org: str) -> list[dict]:
    return su.execute("SELECT action, details FROM ccm.audit WHERE org_id = %s ORDER BY id", (org,)).fetchall()


def _patched(name: str) -> bool:
    if name == "worker":
        from ccm import worker
        return "msgextras" in inspect.getsource(worker.build_payload)
    from ccm import app
    return "msgx_enqueue" in inspect.getsource(app.messages_send)


# ------------------------------------------------------------------ ICS (golden, Maskierung, Faltung)
def test_invite_ics_golden():
    from ccm.ics import fold
    from ccm.w_msgextras import invite_ics
    got = invite_ics(uid="u1@x.test", title="Hi", starts_at=T0, ends_at=T0 + timedelta(hours=1), organizer=("O", "o@x.test"),
                     attendees=[("A", "a@x.test")], dtstamp=STAMP)
    exp = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//RyhCC Mail//Invite 1.0//EN", "CALSCALE:GREGORIAN",
                       "METHOD:REQUEST", "BEGIN:VEVENT", "UID:u1@x.test", "DTSTAMP:20261214T080000Z", "DTSTART:20270102T090000Z",
                       "DTEND:20270102T100000Z", "SEQUENCE:0", "SUMMARY:Hi", 'ORGANIZER;CN="O":mailto:o@x.test',
                       fold('ATTENDEE;CN="A";CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:a@x.test'),
                       "STATUS:CONFIRMED", "TRANSP:OPAQUE", "END:VEVENT", "END:VCALENDAR"]) + "\r\n"
    assert got == exp.encode()


def test_invite_ics_injection_and_folding():
    from ccm.w_msgextras import invite_ics
    data = invite_ics(uid="abc@x.test", title="Team\r\nBEGIN:VALARM; x, y", starts_at=T0, ends_at=T0 + timedelta(hours=2),
                      organizer=('Org "Team"\r\nX-EVIL:1', "org@x.test"),
                      attendees=[("Lan", "lan@x.test"), (None, "not-an-address"), ("Dup", "ORG@x.test"), ("Lan2", "lan@x.test"),
                                 ("Ánh Nguyễn Thị Phương Thảo – sehr langer Name mit Umlauten äöü", "anh@x.test")],
                      location="Room 1;2\nFloor", description="Line1\nLine2\\end", tzid="Europe/Berlin", sequence=2, dtstamp=STAMP)
    text = data.decode("utf-8")
    lines = text.split("\r\n")
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    assert all(len(x.encode("utf-8")) <= 75 for x in lines)
    unfolded = text.replace("\r\n ", "")
    ul = unfolded.split("\r\n")
    assert not any(x.startswith(("BEGIN:VALARM", "X-EVIL")) for x in ul)
    assert "SUMMARY:Team BEGIN:VALARM\\; x\\, y" in ul
    assert "LOCATION:Room 1\\;2 Floor" in ul and "DESCRIPTION:Line1\\nLine2\\\\end" in ul
    assert 'ORGANIZER;CN="Org Team X-EVIL:1":mailto:org@x.test' in ul
    att_lines = [x for x in ul if x.startswith("ATTENDEE")]
    assert len(att_lines) == 2 and att_lines[0].endswith(":mailto:lan@x.test")      # ungültig, doppelt, Organisator entfallen
    assert "X-WR-TIMEZONE:Europe/Berlin" in ul and "SEQUENCE:2" in ul and "METHOD:REQUEST" in ul
    for bad in ({"uid": "a b"}, {"organizer": ("O", "kaputt")}, {"ends_at": T0}):
        kw = {"uid": "u@x", "title": "t", "starts_at": T0, "ends_at": T0 + timedelta(hours=1), "organizer": ("O", "o@x.test"), **bad}
        with pytest.raises(ValueError):
            invite_ics(**kw)


# ------------------------------------------------------------------ EML-Baustein
def test_eml_builder_unit():
    from ccm import eml
    data = eml.build(from_=('Vorstand "Ä"', "vorstand@x.test"), to=[{"email": "a@ext.test", "name": "Ánh"}, {"email": "bad"}],
                     cc=["c@ext.test"], subject="Grüße\r\nBcc: evil@x.test", date=T0, message_id="<m1@x.test>",
                     references="<r1@x.test> <r2@x.test>", text="Hallo", html="<p>Hallo</p>",
                     attachments=[("a.pdf", "application/pdf", b"%PDF-1"), ("invite.ics", "text/calendar; method=REQUEST; charset=UTF-8",
                                                                            b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n")],
                     extra_headers={"X-RyhCC-Export": "outbound", "Bcc": "nope", "X-Bad\r\nInjected": "1"})
    assert b"\r\n" in data and b"\nBcc" not in data and b"Injected" not in data
    msg = email.message_from_bytes(data, policy=policy.default)
    assert msg["Subject"] == "Grüße Bcc: evil@x.test" and msg["Bcc"] is None
    assert msg["From"].addresses[0].addr_spec == "vorstand@x.test"
    assert [a.addr_spec for a in msg["To"].addresses] == ["a@ext.test"] and msg["Cc"].addresses[0].addr_spec == "c@ext.test"
    assert msg["Message-ID"] == "<m1@x.test>" and msg["X-RyhCC-Export"] == "outbound"
    assert msg.get_content_type() == "multipart/mixed"
    body = msg.get_body(preferencelist=("plain",))
    assert body.get_content().strip() == "Hallo"
    parts = list(msg.iter_attachments())
    assert [p.get_filename() for p in parts] == ["a.pdf", "invite.ics"]
    assert parts[0].get_content() == b"%PDF-1"
    assert parts[1].get_content_type() == "text/calendar" and parts[1].get_param("method") == "REQUEST"
    assert eml.safe_filename("Re: Bericht/2026 <x>\r\n") == "Re_ Bericht_2026 _x.eml" and eml.safe_filename("") == "message.eml"


# ------------------------------------------------------------------ 1 Versandart wechseln
def test_mode_change(api, orgs, su):
    a, b = orgs
    cid = contact(su, a["org"], "lan@ext.test")
    c = api(a)
    m = c.post("/api/messages", json={"mode": "conversation"}).json()
    m = c.patch(f"/api/messages/{m['message_id']}", json={"version": m["version"], "subject": "Hi {{first_name}}",
                                                           "body_html": "<p>Hallo {{first_name}}, Gruß</p>",
                                                           "to": [{"email": "Lan@ext.test"}], "cc": [{"email": "stranger@ext.test"}]}).json()
    mid = m["message_id"]
    assert c.patch(f"/api/messages/{mid}/mode", json={"mode": "nope", "version": m["version"]}).status_code == 422
    assert c.patch(f"/api/messages/{mid}/mode", json={"mode": "individual"}).status_code == 422
    assert c.patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": m["version"] + 5}).json()["error"] == "version_conflict"
    assert api(b).patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": m["version"]}).status_code == 404
    r = c.patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": m["version"]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["mode"] == "individual" and j["recipients"]["contact_ids"] == [str(cid)] and j["to"] == [] and j["cc"] == []
    assert j["mode_change"] == {"from": "conversation", "to": "individual", "recipients": 1, "dropped_addresses": 1,
                                "review_required": True, "placeholders_inactive": []}
    assert j["declaration_regular"] is False and j["version"] == m["version"] + 1
    # zurück als Gruppe: Kontakte -> Bcc, Platzhalter inaktiv
    r = c.patch(f"/api/messages/{mid}/mode", json={"mode": "group", "version": j["version"]}).json()
    assert r["mode"] == "conversation" and [x["email"] for x in r["bcc"]] == ["lan@ext.test"] and r["to"] == []
    assert r["mode_change"]["placeholders_inactive"] == ["first_name"]
    r = c.patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": r["version"]}).json()
    r = c.patch(f"/api/messages/{mid}/mode", json={"mode": "conversation", "version": r["version"], "placeholders": "remove"}).json()
    assert "{{" not in r["body_html"] and "{{" not in r["subject"] and "Gruß" in r["body_html"]
    # Antwortentwürfe bleiben Unterhaltung; versandte Nachrichten sind keine Entwürfe
    su.execute("UPDATE ccm.messages SET in_reply_to = '<x@ext.test>' WHERE message_id = %s", (mid,))
    assert c.patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": r["version"]}).status_code == 422
    sent, _ = sent_message(su, a)
    assert c.patch(f"/api/messages/{sent}/mode", json={"mode": "individual", "version": 1}).json()["error"] == "not_a_draft"
    v = user(su, a, "viewer")
    assert api(v, "viewer").patch(f"/api/messages/{mid}/mode", json={"mode": "individual", "version": r["version"]}).status_code == 403
    assert any(x["action"] == "message.mode_changed" for x in audit_actions(su, a["org"]))


# ------------------------------------------------------------------ 2 Optionen
def test_options(api, orgs, su):
    a, b = orgs
    c = api(a)
    m = c.post("/api/messages", json={"mode": "conversation"}).json()
    mid = m["message_id"]
    g = c.get(f"/api/messages/{mid}/options").json()
    assert g["priority"] == "normal" and g["send_at"] is None and g["identity"] is None and g["version"] == m["version"]
    r = c.put(f"/api/messages/{mid}/options", json={"priority": "high"})
    assert r.status_code == 200 and r.json()["priority"] == "high" and r.json()["version"] == m["version"] + 1
    assert c.put(f"/api/messages/{mid}/options", json={"priority": "urgent"}).status_code == 422
    soon = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    assert c.put(f"/api/messages/{mid}/options", json={"send_at": soon}).json()["details"]["fields"]["send_at"] == "out_of_range"
    assert c.put(f"/api/messages/{mid}/options", json={"send_at": "2027-01-01T10:00:00"}).status_code == 422   # ohne Zeitzone
    later = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    r = c.patch(f"/api/messages/{mid}/options", json={"send_at": later.isoformat()}).json()
    assert datetime.fromisoformat(r["send_at"]) == later
    assert c.put(f"/api/messages/{mid}/options", json={"identity_id": str(uuid.uuid4())}).json()["details"]["code"] == "identity_not_allowed"
    r = c.put(f"/api/messages/{mid}/options", json={"identity_id": str(a["sender"]), "send_at": None}).json()
    assert r["identity"]["id"] == str(a["sender"]) and r["identity"]["mode"] == "own" and r["send_at"] is None
    assert c.put(f"/api/messages/{mid}/options", json={"priority": "low", "version": 1}).json()["error"] == "version_conflict"
    assert api(b).get(f"/api/messages/{mid}/options").status_code == 404
    assert api(b).put(f"/api/messages/{mid}/options", json={"priority": "low"}).status_code == 404
    v = user(su, a, "viewer")
    cv = api(v, "viewer")
    assert cv.get(f"/api/messages/{mid}/options").status_code == 200
    assert cv.put(f"/api/messages/{mid}/options", json={"priority": "low"}).status_code == 403
    sent, _ = sent_message(su, a)
    assert c.put(f"/api/messages/{sent}/options", json={"priority": "low"}).json()["error"] == "not_a_draft"


# ------------------------------------------------------------------ 4 Richtlinie, Senden rückgängig
def test_sending_policy(api, orgs, su):
    a, b = orgs
    c = api(a)
    assert c.get("/api/sending/policy").json()["undo_seconds"] == 10
    s = user(su, a, "sender")
    assert api(s, "sender").put("/api/sending/policy", json={"undo_seconds": 0}).status_code == 403
    assert c.put("/api/sending/policy", json={"undo_seconds": 7}).status_code == 422
    assert c.put("/api/sending/policy", json={"undo_seconds": True}).status_code == 422
    assert c.put("/api/sending/policy", json={"undo_seconds": 30}).json()["undo_seconds"] == 30
    assert api(b).get("/api/sending/policy").json()["undo_seconds"] == 10              # andere Organisation unberührt
    assert any(x["action"] == "sending.policy" and x["details"] == {"undo_seconds": 30} for x in audit_actions(su, a["org"]))


def test_undo_window_and_recall(api, orgs, su):
    a, b = orgs
    cid = ready_contact(su, a)
    m = draft(su, a, contacts=[cid])
    key = uuid.uuid4()
    before = used_today(a["org"])
    with as_app(a["org"]) as c:
        r = enqueue(c, a, m, 1, idem=key)
    assert r["undo_seconds"] == 10 and r["replay"] is False and r["undo_until"]
    jobs = su.execute("SELECT * FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchall()
    assert len(jobs) == 1 and jobs[0]["not_before"] > datetime.now(timezone.utc) + timedelta(seconds=5)
    assert claim(m["message_id"]) == []                                                   # Rückrufzeit läuft
    assert used_today(a["org"]) == before + 1
    with as_app(a["org"]) as c:                                                           # Wiederholung = Replay
        assert enqueue(c, a, m, 1, idem=key)["replay"] is True
    # nicht in der Liste geplanter Nachrichten
    assert all(x["id"] != str(m["message_id"]) for x in api(a).get("/api/sending/scheduled").json()["items"])
    assert api(b).post(f"/api/messages/{m['message_id']}/recall").status_code == 404
    other = user(su, a, "sender")
    assert api(other, "sender").post(f"/api/messages/{m['message_id']}/recall").status_code == 403   # nicht eingereiht
    v = user(su, a, "viewer")
    assert api(v, "viewer").post(f"/api/messages/{m['message_id']}/recall").status_code == 403
    r = api(a).post(f"/api/messages/{m['message_id']}/recall")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["state"] == "draft" and j["version"] == m["version"] + 1 and j["recall"]["released"] == 1
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()["n"] == 0
    assert used_today(a["org"]) == before
    assert api(a).post(f"/api/messages/{m['message_id']}/recall").json()["error"] == "not_queued"
    # verspätete Wiederholung des alten Sendeaufrufs sendet nicht erneut
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="version_conflict"):
        enqueue(c, a, m, 1, idem=key)
    # erneut senden (neue Version), Rückrufzeit ablaufen lassen, vergeben -> zu spät
    with as_app(a["org"]) as c:
        enqueue(c, a, m, 1, version=j["version"])
    su.execute("UPDATE ccm.send_jobs SET not_before = now() - interval '1 second', next_attempt_at = now() - interval '1 second' "
               "WHERE message_id = %s", (m["message_id"],))
    assert len(claim(m["message_id"])) == 1
    r = api(a).post(f"/api/messages/{m['message_id']}/recall")
    assert r.status_code == 409 and r.json()["error"] == "too_late"
    acts = [x["action"] for x in audit_actions(su, a["org"])]
    assert "message.recalled" in acts and "message.send_extras" in acts


def test_undo_zero_sends_immediately(su, orgs):
    a, _ = orgs
    su.execute("INSERT INTO ccm.sending_policies(org_id, undo_seconds) VALUES (%s, 0)", (a["org"],))
    cid = ready_contact(su, a)
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c:
        r = enqueue(c, a, m, 1)
    assert r["undo_seconds"] == 0 and r["undo_until"] is None
    assert len(claim(m["message_id"])) == 1


def test_scheduled_via_options(api, orgs, su):
    a, b = orgs
    cid = ready_contact(su, a)
    m = draft(su, a, contacts=[cid])
    c = api(a)
    later = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0)
    o = c.put(f"/api/messages/{m['message_id']}/options", json={"send_at": later.isoformat()}).json()
    with as_app(a["org"]) as ca:
        r = enqueue(ca, a, m, 1, version=o["version"])
    assert r["undo_seconds"] == 0 and datetime.fromisoformat(r["send_at"]) == later
    items = c.get("/api/sending/scheduled").json()["items"]
    it = next(x for x in items if x["id"] == str(m["message_id"]))
    assert it["name"] == "Hello" and it["recipients"] == 1 and datetime.fromisoformat(it["scheduled_at"]) == later and it["mine"]
    assert all(x["id"] != str(m["message_id"]) for x in api(b).get("/api/sending/scheduled").json()["items"])
    assert c.get(f"/api/messages/{m['message_id']}/options").json()["scheduled_for"] is not None
    assert api(b).delete(f"/api/sending/scheduled/{m['message_id']}").status_code == 404
    r = c.delete(f"/api/sending/scheduled/{m['message_id']}")
    assert r.status_code == 200 and r.json()["state"] == "draft"
    assert c.get(f"/api/messages/{m['message_id']}/options").json()["send_at"] is None
    assert "message.unscheduled" in [x["action"] for x in audit_actions(su, a["org"])]
    # Termin inzwischen vergangen: kein stiller Sofortversand
    su.execute("UPDATE ccm.message_options SET send_at = now() - interval '1 minute' WHERE message_id = %s", (m["message_id"],))
    ver = su.execute("SELECT version FROM ccm.messages WHERE message_id = %s", (m["message_id"],)).fetchone()["version"]
    with as_app(a["org"]) as ca, pytest.raises(psycopg.Error, match="invalid"):
        enqueue(ca, a, m, 1, version=ver)


# ------------------------------------------------------------------ 3 Vertretung
def test_delegations(api, orgs, su):
    a, b = orgs
    board = second_sender_identity(su, a)
    s1 = user(su, a, "sender", f"s1@{domain(a)}")           # persönliche Identität: Domain = verifizierte Absenderdomain
    s2 = user(su, a, "sender", f"s2@{domain(a)}")
    vw = user(su, a, "viewer", f"v@{domain(a)}")
    co, c1, c2 = api(a), api(s1, "sender"), api(s2, "sender")
    ids_owner = co.get("/api/delegations/identities").json()
    assert ids_owner["current"] == str(a["sender"])
    assert {(x["id"], x["mode"]) for x in ids_owner["items"]} == {(str(a["sender"]), "own"), (str(board), "own")}
    ids1 = c1.get("/api/delegations/identities").json()["items"]
    assert {(x["id"], x["kind"], x["mode"]) for x in ids1} == {(str(a["sender"]), "org", "own"), (str(s1["user"]), "personal", "own")}
    # Organisationsidentität nur durch owner/admin
    assert c1.post("/api/delegations", json={"user_id": str(s2["user"]), "mode": "send_as", "sender_id": str(board)}).status_code == 403
    r = co.post("/api/delegations", json={"user_id": str(s1["user"]), "mode": "send_as", "sender_id": str(board)})
    assert r.status_code == 201, r.text
    org_dlg = r.json()
    assert org_dlg["scope"] == "org" and org_dlg["identity_email"] == f"vorstand@{domain(a)}"
    assert (str(board), "send_as") in {(x["id"], x["mode"]) for x in c1.get("/api/delegations/identities").json()["items"]}
    # persönliche Vertretung
    assert c1.post("/api/delegations", json={"user_id": str(s1["user"]), "mode": "send_as"}).status_code == 422
    assert c1.post("/api/delegations", json={"user_id": str(b["user"]), "mode": "send_as"}).status_code == 404
    assert c1.post("/api/delegations", json={"user_id": str(vw["user"]), "mode": "send_as"}).json()["details"]["fields"]["user_id"] == "cannot_send"
    assert c1.post("/api/delegations", json={"user_id": str(s2["user"]), "mode": "admin"}).status_code == 422
    r = c1.post("/api/delegations", json={"user_id": str(s2["user"]), "mode": "on_behalf"})
    assert r.status_code == 201, r.text
    pers = r.json()
    assert pers["scope"] == "personal" and pers["identity_email"] == f"s1@{domain(a)}" and pers["direction"] == "granted"
    got = {(x["id"], x["mode"]) for x in c2.get("/api/delegations/identities").json()["items"]}
    assert (str(s1["user"]), "on_behalf") in got
    # Owner ohne persönliche Identität kann keine persönliche Sendevertretung geben
    assert co.post("/api/delegations", json={"user_id": str(s2["user"]), "mode": "send_as"}).json()["details"]["code"] == "no_personal_identity"
    # Sichtbarkeit
    assert {x["id"] for x in co.get("/api/delegations").json()["items"]} == {org_dlg["id"], pers["id"]}
    l2 = c2.get("/api/delegations").json()["items"]
    assert [x["id"] for x in l2] == [pers["id"]] and l2[0]["direction"] == "received"
    assert api(b).get("/api/delegations").json()["items"] == []
    assert api(b).get("/api/delegations/identities").json()["items"][0]["id"] == str(b["sender"])
    cand = c1.get("/api/delegations/candidates").json()["items"]
    assert str(s1["user"]) not in {str(x["user_id"]) for x in cand} and "email" not in cand[0]
    # Entziehen
    assert c2.delete(f"/api/delegations/{org_dlg['id']}").status_code == 404           # nicht beteiligt
    assert api(b).delete(f"/api/delegations/{pers['id']}").status_code == 404
    assert c1.delete(f"/api/delegations/{pers['id']}").status_code == 204
    assert (str(s1["user"]), "on_behalf") not in {(x["id"], x["mode"]) for x in c2.get("/api/delegations/identities").json()["items"]}
    assert co.delete(f"/api/delegations/{org_dlg['id']}").status_code == 204
    acts = [x for x in audit_actions(su, a["org"]) if x["action"].startswith("delegation.")]
    assert [x["action"] for x in acts] == ["delegation.granted", "delegation.granted", "delegation.revoked", "delegation.revoked"]
    assert "@" not in json.dumps([x["details"] for x in acts])


def test_identity_at_send_and_worker_hooks(api, orgs, su):
    """Identität wird beim Einreihen und zum Versandzeitpunkt geprüft; Worker-Haken setzen From/Sender/Priorität."""
    from ccm.w_msgextras import job_identity
    a, _ = orgs
    s1 = user(su, a, "sender", f"s1@{domain(a)}")
    s2 = user(su, a, "sender", f"s2@{domain(a)}")
    cid = ready_contact(su, a)
    c1, c2 = api(s1, "sender"), api(s2, "sender")
    dlg = c1.post("/api/delegations", json={"user_id": str(s2["user"]), "mode": "on_behalf"}).json()
    m = draft(su, a, contacts=[cid], by=s2["user"])
    o = c2.put(f"/api/messages/{m['message_id']}/options", json={"identity_id": str(s1["user"]), "priority": "high"}).json()
    assert o["identity"]["mode"] == "on_behalf"
    # ein anderes Mitglied ohne Vertretung darf diese Identität nicht verwenden
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="forbidden"):
        enqueue(c, a, m, 1, version=o["version"], by=a["user"])
    with as_app(a["org"]) as c:
        enqueue(c, a, m, 1, version=o["version"], by=s2["user"])
    job = su.execute("SELECT job_id, message_id, kind FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchone()
    with as_worker(a["org"]) as w:
        cur = w.cursor()
        s_default = cur.execute("SELECT * FROM ccm.sender_identities WHERE sender_id = %s", (a["sender"],)).fetchone()
        s, headers = job_identity(cur, dict(job), s_default)
    assert s["from_email"] == f"s1@{domain(a)}" and s["sender_id"] == a["sender"]
    assert headers == {"X-Priority": "1 (Highest)", "Importance": "High", "Sender": f'"User sender" <s2@{domain(a)}>'}
    # Vertretung entzogen -> Job scheitert ohne Versand
    assert c1.delete(f"/api/delegations/{dlg['id']}").status_code == 204
    with as_worker(a["org"]) as w, pytest.raises(LookupError, match="identity_not_allowed"):
        cur = w.cursor()
        job_identity(cur, dict(job), s_default)
    # fremder Mandantenkontext liefert nichts
    with as_worker(orgs[1]["org"]) as w:
        cur = w.cursor()
        assert job_identity(cur, dict(job), s_default) == (s_default, {})


# ------------------------------------------------------------------ 7 Einladungen
def test_invite(api, orgs, su):
    from ccm.w_msgextras import finish
    a, b = orgs
    c = api(a)
    m = c.post("/api/messages", json={"mode": "conversation"}).json()
    mid = m["message_id"]
    m = c.patch(f"/api/messages/{mid}", json={"version": m["version"], "subject": "Treffen", "body_html": "<p>Bitte kommen</p>",
                                              "to": [{"email": "to@ext.test", "name": "To"}], "cc": [{"email": "cc@ext.test"}],
                                              "bcc": [{"email": "secret@ext.test"}]}).json()
    body = {"ics": "BEGIN:VCALENDAR\r\nX-EVIL:1", "title": "Treffen\nBEGIN:VALARM", "starts_at": "2027-01-02T10:00:00+01:00",
            "ends_at": "2027-01-02T11:30:00+01:00", "location": "Saal 1", "description": "Agenda;\nPunkt 1", "timezone": "Europe/Berlin"}
    assert c.post(f"/api/messages/{mid}/invite", json={**body, "ends_at": body["starts_at"]}).status_code == 422
    assert c.post(f"/api/messages/{mid}/invite", json={**body, "timezone": "../etc"}).status_code == 422
    assert c.post(f"/api/messages/{mid}/invite", json={**body, "title": ""}).status_code == 422
    assert api(b).post(f"/api/messages/{mid}/invite", json=body).status_code == 404
    r = c.post(f"/api/messages/{mid}/invite", json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    inv = j["invite"]
    assert inv["sequence"] == 0 and inv["title"] == "Treffen BEGIN:VALARM" and inv["method"] == "REQUEST"
    assert [x["content_type"] for x in j["attachments"]] == ["text/calendar; method=REQUEST; charset=UTF-8"]
    assert j["attachments"][0]["scan_status"] == "clean" and j["version"] > m["version"]
    data = bytes(su.execute("SELECT data FROM ccm.attachments WHERE attachment_id = %s",
                            (inv["attachment"]["attachment_id"],)).fetchone()["data"]).decode()
    ul = data.replace("\r\n ", "").split("\r\n")
    assert "METHOD:REQUEST" in ul and "X-EVIL:1" not in data and not any(x.startswith("BEGIN:VALARM") for x in ul)
    assert "DTSTART:20270102T090000Z" in ul and f'ORGANIZER;CN="Test":mailto:hallo@{domain(a)}' in ul
    assert {x.rsplit(":", 1)[1] for x in ul if x.startswith("ATTENDEE")} == {"to@ext.test", "cc@ext.test"}   # nie Bcc
    # ersetzen: gleiche UID, SEQUENCE + 1, weiterhin genau ein Anhang
    j2 = c.post(f"/api/messages/{mid}/invite", json={**body, "title": "Treffen neu"}).json()
    assert j2["invite"]["uid"] == inv["uid"] and j2["invite"]["sequence"] == 1 and len(j2["attachments"]) == 1
    assert c.get(f"/api/messages/{mid}/invite").json()["title"] == "Treffen neu"
    assert api(b).get(f"/api/messages/{mid}/invite").status_code == 404
    # Worker-Haken: je Job neu erzeugt (Organisator = tatsächlicher Absender, Teilnehmer = Empfänger des Jobs ohne Bcc)
    with as_worker(a["org"]) as w:
        cur = w.cursor()
        mm = cur.execute("SELECT * FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()
        payload = {"attachments": [{"filename": "invite.ics", "content_type": "x", "content": ""}], "headers": {"Message-ID": "<x>"}}
        rc = [{"email": "to@ext.test", "name": "To", "role": "to"}, {"email": "secret@ext.test", "name": None, "role": "bcc"}]
        out = finish(cur, {"kind": "conversation", "job_id": uuid.uuid4(), "message_id": mid}, mm,
                     {"from_name": "Vorstand", "from_email": f"vorstand@{domain(a)}"}, rc, payload, {"X-Priority": "5 (Lowest)"})
    ics = base64.b64decode(out["attachments"][0]["content"]).decode().replace("\r\n ", "")
    assert f"mailto:vorstand@{domain(a)}" in ics and "to@ext.test" in ics and "secret@ext.test" not in ics and "SEQUENCE:1" in ics
    assert out["headers"] == {"Message-ID": "<x>", "X-Priority": "5 (Lowest)"}
    v = user(su, a, "viewer")
    assert api(v, "viewer").post(f"/api/messages/{mid}/invite", json=body).status_code == 403
    assert api(v, "viewer").delete(f"/api/messages/{mid}/invite").status_code == 403
    r = c.delete(f"/api/messages/{mid}/invite")
    assert r.status_code == 200 and r.json()["attachments"] == []
    assert c.delete(f"/api/messages/{mid}/invite").status_code == 404
    sent, _ = sent_message(su, a)
    assert c.post(f"/api/messages/{sent}/invite", json=body).json()["error"] == "not_a_draft"


# ------------------------------------------------------------------ 6 EML
def test_eml_outbound(api, orgs, su):
    a, b = orgs
    pdf = att(su, a, data=b"%PDF-1.4 hello")
    mid, jid = sent_message(su, a, subject="Bericht/Q4 <final>", atts=[pdf])
    r = api(a).get(f"/api/messages/{mid}/eml")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("message/rfc822")
    assert r.headers["content-disposition"] == 'attachment; filename="Bericht_Q4 _final.eml"'
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["cache-control"] == "no-store"
    msg = email.message_from_bytes(r.content, policy=policy.default)
    assert msg["Subject"] == "Bericht/Q4 <final>" and msg["Message-ID"] == f"<ccm-{jid}@{domain(a)}>"
    assert msg["From"].addresses[0].addr_spec == f"hallo@{domain(a)}" and msg["To"].addresses[0].addr_spec == "x@ext.test"
    assert [p.get_content() for p in msg.iter_attachments()] == [b"%PDF-1.4 hello"]
    assert "Body text" in msg.get_body(preferencelist=("plain",)).get_content()
    assert api(b).get(f"/api/messages/{mid}/eml").status_code == 404
    v = user(su, a, "viewer")
    assert api(v, "viewer").get(f"/api/messages/{mid}/eml").status_code == 200
    # Einzelversand: keine Empfängerliste im Export
    cid = contact(su, a["org"], "p@ext.test")
    d = draft(su, a, contacts=[cid])
    msg = email.message_from_bytes(api(a).get(f"/api/messages/{d['message_id']}/eml").content, policy=policy.default)
    assert msg["To"] == "undisclosed-recipients:;" and "p@ext.test" not in msg.as_string() and msg["X-RyhCC-Mode"] == "individual"
    assert "message.exported" in [x["action"] for x in audit_actions(su, a["org"])]


def test_eml_inbound(api, orgs, su):
    a, b = orgs
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (a["org"],))
    good = att(su, a, direction="in", filename="doc.pdf", data=b"%PDF-1.4 in")
    bad = att(su, a, direction="in", filename="evil.pdf", data=b"%PDF-1.4 x", status="infected")
    cid = su.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, participants, last_from, message_count)
                        VALUES (%s,'Frage','frage',%s,'Lan',1) RETURNING conversation_id""", (a["org"], ["lan@ext.test"])).fetchone()["conversation_id"]
    iid = su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, message_id_hdr,
                                                         in_reply_to, references_hdr, from_email, from_name, to_addrs, subject, body_html,
                                                         body_text, auth, received_at)
                        VALUES (%s,%s,%s,'fetched','<in1@ext.test>','<ccm-x@a.test>','<ccm-x@a.test>','lan@ext.test','Lan',%s,
                                'Frage','<p>Hallo</p>','Hallo','{"spf":"pass","dkim":"pass","dmarc":"pass"}',now())
                        RETURNING inbound_id""",
                     (a["org"], cid, uuid.uuid4().hex, json.dumps([{"email": f"info@{a['org']}.test", "name": None}]))).fetchone()["inbound_id"]
    for i, x in enumerate((good, bad)):
        su.execute("INSERT INTO ccm.inbound_attachments(org_id, inbound_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                   (a["org"], iid, x, i))
    c = api(a)
    r = c.get(f"/api/conversations/{cid}/messages/{iid}/eml")
    assert r.status_code == 200, r.text
    msg = email.message_from_bytes(r.content, policy=policy.default)
    assert msg["X-RyhCC-Export"] == "reconstructed" and msg["X-RyhCC-Omitted-Attachments"] == "1"
    assert msg["From"].addresses[0].addr_spec == "lan@ext.test" and msg["Message-ID"] == "<in1@ext.test>"
    assert msg["In-Reply-To"] == "<ccm-x@a.test>" and msg["X-RyhCC-Auth"] == "dkim=pass dmarc=pass spf=pass"
    assert [p.get_filename() for p in msg.iter_attachments()] == ["doc.pdf"]
    assert c.get(f"/api/conversations/{uuid.uuid4()}/messages/{iid}/eml").status_code == 404
    assert api(b).get(f"/api/conversations/{cid}/messages/{iid}/eml").status_code in (403, 404)
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (b["org"],))
    assert api(b).get(f"/api/conversations/{cid}/messages/{iid}/eml").status_code == 404
    # ausgehende Nachricht derselben Unterhaltung
    mid, _ = sent_message(su, a)
    su.execute("UPDATE ccm.messages SET conversation_id = %s WHERE message_id = %s", (cid, mid))
    assert c.get(f"/api/conversations/{cid}/messages/{mid}/eml").headers["content-type"].startswith("message/rfc822")
    su.execute("UPDATE ccm.orgs SET inbox_enabled = false WHERE org_id = %s", (a["org"],))
    assert c.get(f"/api/conversations/{cid}/messages/{iid}/eml").status_code == 403


# ------------------------------------------------------------------ 8 Kontaktnotizen und Verlauf
def test_contact_notes(api, orgs, su):
    a, b = orgs
    cid = contact(su, a["org"], "lan@ext.test")
    co = api(a)
    s = user(su, a, "sender")
    v = user(su, a, "viewer")
    cs, cv = api(s, "sender"), api(v, "viewer")
    r = co.post(f"/api/contacts/{cid}/notes", json={"body": "  Ruft lieber vormittags an.  "})
    assert r.status_code == 201, r.text
    n1 = r.json()
    assert n1["body"] == "Ruft lieber vormittags an." and n1["can_edit"] and n1["author"]["display_name"] == "U"
    assert co.post(f"/api/contacts/{cid}/notes", json={"body": "x" * 5001}).status_code == 422
    assert co.post(f"/api/contacts/{cid}/notes", json={"body": "   "}).status_code == 422
    assert cv.post(f"/api/contacts/{cid}/notes", json={"body": "nope"}).status_code == 403
    n2 = cs.post(f"/api/contacts/{cid}/notes", json={"body": "Mitglied seit 2019"}).json()
    lst = cv.get(f"/api/contacts/{cid}/notes").json()["items"]
    assert [x["id"] for x in lst] == [n2["id"], n1["id"]] and not lst[0]["can_edit"] and not lst[0]["can_delete"]
    assert cs.patch(f"/api/contacts/{cid}/notes/{n1['id']}", json={"body": "geändert"}).status_code == 403
    assert cs.delete(f"/api/contacts/{cid}/notes/{n1['id']}").status_code == 403
    r = cs.patch(f"/api/contacts/{cid}/notes/{n2['id']}", json={"body": "Mitglied seit 2018"}).json()
    assert r["body"] == "Mitglied seit 2018" and r["edited_at"]
    assert co.delete(f"/api/contacts/{cid}/notes/{n2['id']}").status_code == 204          # owner darf löschen (contacts.delete)
    assert api(b).get(f"/api/contacts/{cid}/notes").status_code == 404
    assert api(b).post(f"/api/contacts/{cid}/notes", json={"body": "x"}).status_code == 404
    assert api(b).delete(f"/api/contacts/{cid}/notes/{n1['id']}").status_code == 404
    assert co.get(f"/api/contacts/{cid}/notes?limit=1").json()["next_cursor"] is None
    acts = [x for x in audit_actions(su, a["org"]) if x["action"].startswith("contact.note")]
    assert len(acts) == 4 and "vormittags" not in json.dumps([x["details"] for x in acts])


def test_contact_history(api, orgs, su):
    a, b = orgs
    cid = contact(su, a["org"], "lan@ext.test")
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method)
                  VALUES (%s,%s,'marketing','granted', now() - interval '2 days','imported_evidence')""", (a["org"], cid))
    mid, _ = sent_message(su, a, subject="Einladung Sommerfest", to="lan@ext.test")
    su.execute("UPDATE ccm.send_jobs SET sent_at = now() - interval '1 day' WHERE message_id = %s", (mid,))
    sent_message(su, a, subject="Andere Person", to="other@ext.test")
    c = api(a)
    h = c.get(f"/api/contacts/{cid}/history").json()
    assert [(x["kind"], x["subject"]) for x in h["items"]] == [("message", "Einladung Sommerfest"), ("consent", "granted:imported_evidence")]
    assert set(h["items"][0]) == {"id", "kind", "direction", "subject", "status", "at"} and h["items"][0]["direction"] == "out"
    p1 = c.get(f"/api/contacts/{cid}/history?limit=1").json()
    assert len(p1["items"]) == 1 and p1["next_cursor"]
    p2 = c.get(f"/api/contacts/{cid}/history?limit=1&cursor={p1['next_cursor']}").json()
    assert p2["items"][0]["kind"] == "consent" and p2["next_cursor"] is None
    assert api(b).get(f"/api/contacts/{cid}/history").status_code == 404
    v = user(su, a, "viewer")
    assert api(v, "viewer").get(f"/api/contacts/{cid}/history").status_code == 200


# ------------------------------------------------------------------ Mit Patches (sonst übersprungen)
@pytest.mark.skipif(not _patched("app"), reason="Patch docs/patches/msgx-app.patch nicht eingespielt")
def test_send_endpoint_uses_undo(api, orgs, su):
    a, _ = orgs
    cid = ready_contact(su, a)
    c = api(a)
    m = c.post("/api/messages", json={"mode": "individual"}).json()
    m = c.patch(f"/api/messages/{m['message_id']}", json={"version": m["version"], "subject": "Hallo", "body_html": "<p>Hi</p>",
                                                          "classification": "regular", "declaration_regular": True,
                                                          "recipients": {"contact_ids": [str(cid)]}}).json()
    chk = c.post(f"/api/messages/{m['message_id']}/check").json()
    r = c.post(f"/api/messages/{m['message_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
               json={"confirm": {"version": chk["version"], "recipient_count": 1, "classification": "regular",
                                 "accept_warnings": [w["code"] for w in chk["warnings"]]}})
    assert r.status_code == 202, r.text
    assert r.json()["undo_until"] and r.json()["state"] == "queued"
    assert claim(m["message_id"]) == []
    assert c.post(f"/api/messages/{m['message_id']}/recall").json()["state"] == "draft"


@pytest.mark.skipif(not _patched("worker"), reason="Patch docs/patches/msgx-worker.patch nicht eingespielt")
def test_worker_build_payload_patched(api, orgs, su):
    from ccm import worker
    from ccm.security import seal
    a, _ = orgs
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_k", str(a["sender"])), a["sender"]))
    s1 = user(su, a, "sender", f"s1@{domain(a)}")
    c1 = api(s1, "sender")
    m = c1.post("/api/messages", json={"mode": "conversation"}).json()
    mid = m["message_id"]
    m = c1.patch(f"/api/messages/{mid}", json={"version": m["version"], "subject": "Treffen", "body_html": "<p>Hi</p>",
                                               "classification": "regular", "to": [{"email": "to@ext.test"}],
                                               "bcc": [{"email": "secret@ext.test"}]}).json()
    add_test_recipient(su, a["org"], "to@ext.test")
    add_test_recipient(su, a["org"], "secret@ext.test")
    c1.post(f"/api/messages/{mid}/invite", json={"title": "T", "starts_at": "2027-01-02T10:00:00Z", "ends_at": "2027-01-02T11:00:00Z"})
    o = c1.put(f"/api/messages/{mid}/options", json={"identity_id": str(s1["user"]), "priority": "low"}).json()
    with as_app(a["org"]) as c:
        c.execute("SELECT ccm.msgx_enqueue(%s,%s,%s,%s,%s,2,'regular',%s,NULL)",
                  (a["org"], s1["user"], mid, uuid.uuid4(), o["version"], b"fp"))
    job = su.execute("SELECT job_id, org_id, message_id, kind FROM ccm.send_jobs WHERE message_id = %s", (mid,)).fetchone()
    with as_worker(a["org"]) as w:
        payload, key = worker.build_payload(w.cursor(), dict(job))
    assert key == "re_k" and payload["from"] == f'"User sender" <s1@{domain(a)}>'
    assert payload["headers"]["X-Priority"] == "5 (Lowest)" and "Sender" not in payload["headers"]
    ics = base64.b64decode(payload["attachments"][0]["content"]).decode().replace("\r\n ", "")
    assert f"ORGANIZER;CN=\"User sender\":mailto:s1@{domain(a)}" in ics and "secret@ext.test" not in ics
