"""Strang Veranstaltungen: ICS (RFC 5545), Rückmeldeseite (Token, Warteliste, Frist, GET ohne Wirkung), Einladungsversand über
ccm.enqueue_message (Testmodus, Sperre, Idempotenz, Limits), Erinnerungen (idempotent), Absage, Export, Mandantentrennung, Rechte.
Resend wird nur gemockt (httpx.MockTransport). Die POST-Tests der öffentlichen Seite setzen docs/patches/events-public.patch voraus."""
from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from .conftest import add_test_recipient, connect, make_org

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())

from ccm import ics  # noqa: E402
from ccm import w_events as W  # noqa: E402


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Nach jedem Test alle Mandanten sperren: offene Jobs werden von späteren claim_jobs-Aufrufen nie vergeben."""
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


# ------------------------------------------------------------------ Hilfen
def mk(su, mode: str = "live") -> dict:
    return make_org(su, f"e-{uuid.uuid4().hex[:10]}", mode=mode)


def person(su, org: str, email: str, first="Lan", locale=None, relationship="member", tags=("club",)) -> uuid.UUID:
    return su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, tags, locale)
                         VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING contact_id""",
                      (org, email, email.lower(), first, relationship, list(tags), locale)).fetchone()["contact_id"]


def iso(dt: datetime) -> str:
    return dt.isoformat()


def new_event(c, **kw) -> dict:
    start = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=10)
    body = {"title": "Sommerfest, Teil 1; mit Grill", "description_html": "<p>Mit <b>Musik</b></p><script>alert(1)</script>",
            "starts_at": iso(start), "ends_at": iso(start + timedelta(hours=3)), "timezone": "Europe/Berlin",
            "location": "Vereinsheim, Hauptstr. 1", "online_url": "https://meet.example.org/abc", "allow_plus_ones": 1}
    body.update(kw)
    r = c.post("/api/events", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def invite(c, ev, **sel) -> dict:
    r = c.post(f"/api/events/{ev['event_id']}/invitees", json=sel)
    assert r.status_code == 200, r.text
    return r.json()


def invitees(su, ev) -> list[dict]:
    return su.execute("SELECT * FROM ccm.event_invitees WHERE event_id = %s ORDER BY email_norm", (ev["event_id"],)).fetchall()


def tok(org: str, inv: dict) -> str:
    return W.rsvp_token(org, inv["invitee_id"], inv["token_gen"])


def send(c, ev, count, key=None, resend=False):
    return c.post(f"/api/events/{ev['event_id']}/send-invitations", headers={"Idempotency-Key": str(key or uuid.uuid4())},
                  json={"confirm": {"recipient_count": count}, "resend": resend})


def process(org: str) -> list[str]:
    """Worker-Runde für einen Mandanten (Rolle ccm_worker): Mails rendern und über ccm.event_process_mailing einreihen."""
    out = []
    with connect("ccm_worker") as w:
        due = [m for m in w.execute("SELECT * FROM ccm.event_due_mailings(100)").fetchall() if m["org_id"] == org]
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        for m in due:
            d = W.load_mailing(w.cursor(), m["mailing_id"])
            subject, body, data, fname = W.build_mailing(d)
            out.append(w.execute("SELECT ccm.event_process_mailing(%s,%s,%s,%s,%s) AS r",
                                 (m["mailing_id"], subject, body, data, fname)).fetchone()["r"])
    return out


def public_client(ip: str | None = None):
    from fastapi.testclient import TestClient
    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-Forwarded-For"] = ip or f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.7"
    return c


# ------------------------------------------------------------------ ICS
def test_ics_escaping_folding_crlf():
    assert ics.escape_text("a,b;c\\d\ne\r\nf") == "a\\,b\\;c\\\\d\\ne\\nf"
    start = datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)
    long_title = "Jahresfeier, Ehrungen; Rückblick – " + "Đêm hội cuối năm " * 8
    data = ics.event_ics(uid="abc-123@ccmail.test", start=start, end=start + timedelta(hours=2), summary=long_title,
                         description="Zeile 1\nZeile 2, mit Komma; und Semikolon", location="Saal 3, OG",
                         url="https://meet.example.org/x?y=1", tzid="Europe/Berlin", organizer_name="Netzwerk e.V.",
                         dtstamp=datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc), sequence=2)
    text = data.decode("utf-8")
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")
    lines = text.split("\r\n")[:-1]
    assert all(len(x.encode("utf-8")) <= 75 for x in lines)
    assert any(x.startswith(" ") for x in lines)                       # gefaltet
    for x in lines:
        x.encode("utf-8").decode("utf-8")                              # keine zerteilten UTF-8-Zeichen
    unfolded = text.replace("\r\n ", "")
    props: dict = {}
    for x in unfolded.split("\r\n"):
        if x:
            k, v = x.split(":", 1)
            props.setdefault(k, v)                                      # BEGIN/END: erstes Vorkommen
    assert props["BEGIN"] == "VCALENDAR" and props["VERSION"] == "2.0" and props["METHOD"] == "PUBLISH"
    assert props["UID"] == "abc-123@ccmail.test"
    assert props["DTSTART"] == "20261220T170000Z" and props["DTEND"] == "20261220T190000Z"
    assert props["DTSTAMP"] == "20261201T080000Z" and props["SEQUENCE"] == "2"
    assert props["SUMMARY"] == ics.escape_text(long_title)
    assert props["DESCRIPTION"] == "Zeile 1\\nZeile 2\\, mit Komma\\; und Semikolon"
    assert props["LOCATION"] == "Saal 3\\, OG" and props["URL"] == "https://meet.example.org/x?y=1"
    assert props["STATUS"] == "CONFIRMED" and props["X-WR-TIMEZONE"] == "Europe/Berlin"
    assert unfolded.count("BEGIN:VEVENT") == 1 and unfolded.count("END:VEVENT") == 1
    c = ics.event_ics(uid="x@y", start=start, end=start + timedelta(hours=1), summary="S", cancelled=True, url="http://insecure")
    assert b"STATUS:CANCELLED" in c and b"URL:" not in c
    with pytest.raises(ValueError):
        ics.event_ics(uid="bad uid\r\nX:1", start=start, end=start, summary="S")
    with pytest.raises(ValueError):
        ics.utc(datetime(2026, 1, 1))
    assert ics.fold("A" * 75) == "A" * 75 and ics.fold("A" * 76) == "A" * 75 + "\r\n A"


def test_tokens_and_dates():
    a, b = W.rsvp_token("org-a", "11111111-1111-1111-1111-111111111111"), W.rsvp_token("org-a", "22222222-2222-2222-2222-222222222222")
    assert a != b and len(a) == 32 and a == W.rsvp_token("org-a", "11111111-1111-1111-1111-111111111111")
    assert W.rsvp_token("org-a", "11111111-1111-1111-1111-111111111111", 2) != a
    s, e = datetime(2026, 12, 19, 18, 0), datetime(2026, 12, 19, 21, 30)
    assert W.fmt_when(s, e, "Europe/Berlin", "de") == "Samstag, 19. Dezember 2026, 18:00–21:30 Uhr (Europe/Berlin)"
    assert W.fmt_when(s, e, "Asia/Ho_Chi_Minh", "en") == "Saturday, 19 December 2026, 18:00–21:30 (Asia/Ho Chi Minh)"
    assert W.fmt_when(s, e, "Asia/Ho_Chi_Minh", "vi").startswith("Thứ Bảy, ngày 19 tháng 12 năm 2026")
    assert " – " in W.fmt_when(s, e + timedelta(days=1), "UTC", "en")
    assert W.pick_locale("de-DE", "en") == "de" and W.pick_locale(None, "vi") == "vi" and W.pick_locale("fr", "xx") == "en"


# ------------------------------------------------------------------ Veranstaltungen: Eingaben, Rechte, Trennung
def test_event_crud_and_validation(su, api):
    o = mk(su)
    c = api(o)
    ev = new_event(c, external_ref={"calendar": "cal-123", "booking_system": "B-9"})
    assert ev["status"] == "draft" and ev["version"] == 1 and "<script" not in ev["description_html"]
    assert ev["external_ref"] == {"calendar": "cal-123", "booking_system": "B-9"} and ev["reminder_offsets"] == [168, 24]
    start = datetime.now(timezone.utc) + timedelta(days=3)
    bad = [({"online_url": "http://x.example"}, "online_url"), ({"ends_at": iso(start - timedelta(hours=1))}, "ends_at"),
           ({"timezone": "Mars/Olympus"}, "timezone"), ({"allow_plus_ones": 6}, "allow_plus_ones"),
           ({"capacity": 0}, "capacity"), ({"title": "a\nb"}, "title"), ({"starts_at": "2026-12-20T10:00:00"}, "starts_at"),
           ({"reminder_offsets": [1, 2, 3, 4, 5, 6]}, "reminder_offsets"), ({"reminder_offsets": [0]}, "reminder_offsets"),
           ({"external_ref": {"Bad Key": "x"}}, "external_ref"), ({"rsvp_deadline": iso(start + timedelta(days=5))}, "rsvp_deadline")]
    for patch, field in bad:
        body = {"title": "X", "starts_at": iso(start), "ends_at": iso(start + timedelta(hours=2)), **patch}
        r = c.post("/api/events", json=body)
        assert r.status_code == 422 and field in r.json()["details"]["fields"], (patch, r.text)
    r = c.patch(f"/api/events/{ev['event_id']}", json={"capacity": 50, "reminder_offsets": [24, 72, 24], "version": 1})
    assert r.status_code == 200 and r.json()["capacity"] == 50 and r.json()["reminder_offsets"] == [72, 24] and r.json()["version"] == 2
    assert c.patch(f"/api/events/{ev['event_id']}", json={"title": "Y", "version": 1}).status_code == 409
    assert c.get("/api/events").json()["items"][0]["event_id"] == ev["event_id"]
    assert c.get("/api/events?status=bogus").status_code == 422
    assert c.post(f"/api/events/{ev['event_id']}/publish").json()["status"] == "published"
    assert c.delete(f"/api/events/{ev['event_id']}").status_code == 409             # erst absagen
    assert c.get("/api/events/features").json()["enabled"] is True
    pv = c.get(f"/api/events/{ev['event_id']}/preview?kind=invitation&locale=de").json()
    assert pv["subject"] == "Einladung: Sommerfest, Teil 1; mit Grill" and "Zusagen" in pv["html"] and "Uhr" in pv["html"]
    ics_r = c.get(f"/api/events/{ev['event_id']}/event.ics")
    assert ics_r.status_code == 200 and ics_r.headers["content-type"].startswith("text/calendar")
    assert b"SUMMARY:Sommerfest\\, Teil 1\\; mit Grill" in ics_r.content.replace(b"\r\n ", b"")
    assert c.post(f"/api/events/{ev['event_id']}/cancel", json={}).json()["status"] == "cancelled"
    assert c.delete(f"/api/events/{ev['event_id']}").status_code == 204
    assert c.get(f"/api/events/{ev['event_id']}").status_code == 404


def test_roles(su, api):
    o = mk(su)
    owner = api(o)
    ev = new_event(owner)
    cid = person(su, o["org"], "r@x.test")
    viewer = api(o, "viewer")
    assert viewer.get(f"/api/events/{ev['event_id']}").status_code == 200
    assert viewer.get(f"/api/events/{ev['event_id']}/invitees").status_code == 200
    assert viewer.post("/api/events", json={"title": "X"}).status_code == 403
    assert viewer.patch(f"/api/events/{ev['event_id']}", json={"title": "X"}).status_code == 403
    assert viewer.post(f"/api/events/{ev['event_id']}/invitees", json={"contact_ids": [str(cid)]}).status_code == 403
    assert viewer.post(f"/api/events/{ev['event_id']}/publish").status_code == 403
    assert send(viewer, ev, 1).status_code == 403
    assert viewer.get(f"/api/events/{ev['event_id']}/export.csv").status_code == 403
    sender = api(o, "sender")
    assert invite(sender, ev, contact_ids=[str(cid)])["added"] == 1
    assert sender.post(f"/api/events/{ev['event_id']}/publish").status_code == 200
    assert send(sender, ev, 1).status_code == 202
    perms = {r["permission"] for r in su.execute("SELECT permission FROM ccm.role_permissions WHERE role = 'viewer'").fetchall()}
    assert "events.read" in perms and not {"events.write", "events.send"} & perms


def test_tenant_isolation(su, api):
    a, b = mk(su), mk(su)
    ca, cb = api(a), api(b)
    ev = new_event(ca)
    cid = person(su, a["org"], "iso@x.test")
    invite(ca, ev, contact_ids=[str(cid)])
    eid = ev["event_id"]
    for path in ("", "/invitees", "/stats", "/send-check", "/event.ics", "/preview"):
        assert cb.get(f"/api/events/{eid}{path}").status_code == 404, path
    assert cb.patch(f"/api/events/{eid}", json={"title": "x"}).status_code == 404
    assert cb.post(f"/api/events/{eid}/publish").status_code == 404
    assert send(cb, ev, 1).status_code == 404
    assert cb.get("/api/events").json()["items"] == []
    evb = new_event(cb)
    r = cb.post(f"/api/events/{evb['event_id']}/invitees", json={"contact_ids": [str(cid)]})    # fremder Kontakt
    assert r.status_code == 422
    inv = invitees(su, ev)[0]
    ca.post(f"/api/events/{eid}/publish")
    pc = public_client()
    assert pc.get(f"/e/{a['org']}/{tok(a['org'], inv)}").status_code == 200
    assert pc.get(f"/e/{b['org']}/{tok(a['org'], inv)}").status_code == 404      # Token gehört zu Mandant A
    assert cb.patch(f"/api/events/{eid}/invitees/{inv['invitee_id']}", json={"status": "accepted"}).status_code == 404


# ------------------------------------------------------------------ Öffentliche Rückmeldeseite
def test_rsvp_flow_waitlist_deadline_get_safe(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    ev = new_event(c, capacity=2, allow_plus_ones=1)
    for e, loc in (("a@x.test", "de"), ("b@x.test", "vi"), ("c@x.test", None)):
        person(su, org, e, locale=loc)
    assert invite(c, ev, tags=["club"])["added"] == 3
    assert c.post(f"/api/events/{ev['event_id']}/publish").status_code == 200
    ia, ib, ic = invitees(su, ev)
    pc = public_client()

    # GET mit Vorauswahl ändert nichts (Link-Scanner)
    before = dict(su.execute("SELECT status, responded_at, updated_at FROM ccm.event_invitees WHERE invitee_id = %s",
                             (ia["invitee_id"],)).fetchone())
    r = pc.get(f"/e/{org}/{tok(org, ia)}?r=accepted")
    assert r.status_code == 200 and "Sommerfest" in r.text and "Ihre Rückmeldung" in r.text      # Sprache des Kontakts (de)
    assert 'value="accepted" checked' in r.text and "<script" not in r.text
    assert "default-src 'none'" in r.headers["content-security-policy"] and "nonce-" in r.headers["content-security-policy"]
    assert "x-ccm-page-csp" not in r.headers                                                    # Patch angewendet
    assert pc.head(f"/e/{org}/{tok(org, ia)}?r=declined").status_code in (200, 405)
    after = dict(su.execute("SELECT status, responded_at, updated_at FROM ccm.event_invitees WHERE invitee_id = %s",
                            (ia["invitee_id"],)).fetchone())
    assert before == after and after["status"] == "invited"
    assert "Phản hồi của bạn" in pc.get(f"/e/{org}/{tok(org, ib)}").text
    assert "Your response" in pc.get(f"/e/{org}/{tok(org, ic)}", headers={"Accept-Language": "en-GB,en;q=0.9"}).text

    # Zusage mit Begleitperson füllt die Kapazität (2 Plätze); ohne X-CCM-Request/Cookie (Formular aus dem Mailprogramm)
    r = pc.post(f"/e/{org}/{tok(org, ia)}", data={"status": "accepted", "plus_ones": "1", "comment": "Komme gern"})
    assert r.status_code == 200, r.text[:300]
    assert "gespeichert" in r.text
    row = su.execute("SELECT * FROM ccm.event_invitees WHERE invitee_id = %s", (ia["invitee_id"],)).fetchone()
    assert row["status"] == "accepted" and row["plus_ones"] == 1 and row["comment"] == "Komme gern" and row["response_by"] == "guest"
    # idempotent
    t0 = row["responded_at"]
    r = pc.post(f"/e/{org}/{tok(org, ia)}", data={"status": "accepted", "plus_ones": "1", "comment": "Komme gern"})
    assert r.status_code == 200 and "unverändert" in r.text
    assert su.execute("SELECT responded_at FROM ccm.event_invitees WHERE invitee_id = %s", (ia["invitee_id"],)).fetchone()["responded_at"] == t0
    # voll -> Warteliste
    r = pc.post(f"/e/{org}/{tok(org, ib)}", data={"status": "accepted", "plus_ones": "0", "lang": "en"})
    assert r.status_code == 200 and "waiting list" in r.text
    assert su.execute("SELECT status FROM ccm.event_invitees WHERE invitee_id = %s", (ib["invitee_id"],)).fetchone()["status"] == "waitlist"
    # ungültige Eingaben
    assert pc.post(f"/e/{org}/{tok(org, ic)}", data={"status": "maybe"}).status_code == 422
    assert pc.post(f"/e/{org}/{tok(org, ic)}", data={"status": "accepted", "plus_ones": "2"}).status_code == 422
    assert pc.post(f"/e/{org}/{tok(org, ic)}", data={"status": "declined", "comment": "x" * 501}).status_code == 422
    # falsches Token
    assert pc.get(f"/e/{org}/{'A' * 32}").status_code == 404
    assert pc.post(f"/e/{org}/{'A' * 32}", data={"status": "accepted"}).status_code == 404
    assert pc.get(f"/e/{org}/short").status_code == 404
    # Absage ist immer möglich, gibt keinen Platz automatisch an die Warteliste (Veranstalter entscheidet)
    assert pc.post(f"/e/{org}/{tok(org, ia)}", data={"status": "declined"}).status_code == 200
    assert su.execute("SELECT status, plus_ones FROM ccm.event_invitees WHERE invitee_id = %s",
                      (ia["invitee_id"],)).fetchone() == {"status": "declined", "plus_ones": 0}
    # Frist abgelaufen
    su.execute("UPDATE ccm.events SET rsvp_deadline = now() - interval '1 minute' WHERE event_id = %s", (ev["event_id"],))
    r = pc.post(f"/e/{org}/{tok(org, ic)}", data={"status": "accepted"})
    assert r.status_code == 409 and "deadline has passed" in r.text
    assert su.execute("SELECT status FROM ccm.event_invitees WHERE invitee_id = %s", (ic["invitee_id"],)).fetchone()["status"] == "invited"
    assert 'type="radio"' not in pc.get(f"/e/{org}/{tok(org, ic)}").text
    # ICS über den persönlichen Link
    r = pc.get(f"/e/{org}/{tok(org, ic)}/event.ics")
    assert r.status_code == 200 and r.content.startswith(b"BEGIN:VCALENDAR\r\n") and b"ATTENDEE" not in r.content
    stats = c.get(f"/api/events/{ev['event_id']}/stats").json()
    assert stats["by_status"]["waitlist"] == 1 and stats["by_status"]["declined"] == 1 and stats["seats_taken"] == 0
    log = su.execute("SELECT details FROM ccm.audit WHERE action = 'event.rsvp' AND target_id = %s ORDER BY id", (str(ia["invitee_id"]),)).fetchall()
    assert [x["details"]["to"] for x in log] == ["accepted", "declined"]
    assert all("Komme" not in json.dumps(x["details"]) and "@" not in json.dumps(x["details"]) for x in log)


def test_draft_event_not_public(su, api):
    o = mk(su)
    c = api(o)
    ev = new_event(c)
    person(su, o["org"], "d@x.test")
    invite(c, ev, tags=["club"])
    inv = invitees(su, ev)[0]
    assert public_client().get(f"/e/{o['org']}/{tok(o['org'], inv)}").status_code == 404


# ------------------------------------------------------------------ Einladungsversand
def test_send_locked_org(su, api):
    o = mk(su, mode="locked")
    c = api(o)
    ev = new_event(c)
    person(su, o["org"], "l@x.test")
    invite(c, ev, tags=["club"])
    c.post(f"/api/events/{ev['event_id']}/publish")
    chk = c.get(f"/api/events/{ev['event_id']}/send-check").json()
    assert {"code": "sending_locked"} in chk["blockers"]
    r = send(c, ev, 1)
    assert r.status_code == 403 and r.json()["error"] == "sending_locked"
    assert su.execute("SELECT count(*) AS n FROM ccm.event_mailings WHERE event_id = %s", (ev["event_id"],)).fetchone()["n"] == 0


def test_send_internal_only_and_idempotency(su, api):
    from ccm import resend, worker
    from ccm.security import seal
    o = mk(su, mode="internal_only")
    org = o["org"]
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_test_key", str(o["sender"])), o["sender"]))
    c = api(o)
    ev = new_event(c)
    person(su, org, "tester@x.test", first="Minh", locale="de")
    person(su, org, "extern@x.test")
    person(su, org, "norel@x.test", relationship=None)
    add_test_recipient(su, org, "tester@x.test")
    invite(c, ev, tags=["club"])
    assert send(c, ev, 1).status_code == 409                   # noch Entwurf
    c.post(f"/api/events/{ev['event_id']}/publish")
    chk = c.get(f"/api/events/{ev['event_id']}/send-check").json()
    assert chk["recipient_count"] == 1 and chk["skipped"] == {"not_test_recipient": 1, "relationship_missing": 1}
    assert chk["sending_mode"] == "internal_only" and chk["blockers"] == []
    r = send(c, ev, 3)
    assert r.status_code == 409 and r.json()["error"] == "confirm_mismatch" and r.json()["details"]["recipient_count"] == 1
    key = uuid.uuid4()
    r = send(c, ev, 1, key)
    assert r.status_code == 202 and r.json()["recipient_count"] == 1 and r.json()["replay"] is False
    assert send(c, ev, 1, key).json()["replay"] is True                                # gleiche Anfrage
    assert send(c, ev, 1, key, resend=True).status_code == 409                       # gleicher Schlüssel, andere Bestätigung
    r = send(c, ev, 1)                                                                 # schon beauftragt
    assert r.status_code == 422 and r.json()["error"] == "send_blocked"

    assert process(org) == ["queued"]
    assert process(org) == []
    inv = {i["email_norm"]: i for i in invitees(su, ev)}
    assert inv["tester@x.test"]["invited_at"] is not None and inv["extern@x.test"]["invited_at"] is None
    mg = su.execute("SELECT * FROM ccm.event_mailings WHERE event_id = %s", (ev["event_id"],)).fetchone()
    assert mg["status"] == "queued" and mg["idem_key"].startswith(f"evinv:{ev['event_id']}:")
    m = su.execute("SELECT * FROM ccm.messages WHERE message_id = %s", (mg["message_id"],)).fetchone()
    assert m["mode"] == "individual" and m["classification"] == "regular" and m["declaration_regular"] and m["state"] == "queued"
    assert m["queued_by"] == o["user"] and m["subject"] == "Einladung: Sommerfest, Teil 1; mit Grill"
    rc = su.execute("SELECT email_norm FROM ccm.message_recipients WHERE message_id = %s", (m["message_id"],)).fetchall()
    assert [x["email_norm"] for x in rc] == ["tester@x.test"]
    att = su.execute("""SELECT a.* FROM ccm.message_attachments ma JOIN ccm.attachments a USING (attachment_id)
                         WHERE ma.message_id = %s""", (m["message_id"],)).fetchone()
    assert att["scan_status"] == "clean" and att["scan_detail"] == "generated:ics" and att["content_type"] == "text/calendar"
    t = tok(org, inv["tester@x.test"])
    assert f"/e/{org}/{t}?r=accepted" in m["body_html"] and f"/e/{org}/{t}?r=declined" in m["body_html"]
    assert f"/e/{org}/{t}?r=tentative" in m["body_html"]

    # Mail des Jobs (Worker, gemockter Versand)
    with connect("ccm_worker") as w:
        jobs = [j for j in w.execute("SELECT * FROM ccm.claim_jobs(50, '1 minute')").fetchall() if j["org_id"] == org]
        assert len(jobs) == 1
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        payload, key_ = worker.build_payload(w.cursor(), jobs[0])
    assert key_ == "re_test_key" and payload["to"] == ['"Minh" <tester@x.test>']
    assert payload["attachments"][0]["content_type"] == "text/calendar"
    assert base64.b64decode(payload["attachments"][0]["content"]).startswith(b"BEGIN:VCALENDAR\r\n")
    assert "Zusagen" in payload["html"] and f"/e/{org}/{t}?r=accepted" in payload["text"]
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["Idempotency-Key"]
        return httpx.Response(200, json={"id": "re_mock_ev"})
    assert resend.send(key_, payload, jobs[0]["provider_key"], transport=httpx.MockTransport(handler)) == ("sent", "re_mock_ev", None)
    assert seen["key"] == f"ccm-{jobs[0]['job_id']}"


def test_user_rate_limit_retries(su, api):
    o = mk(su)
    org = o["org"]
    su.execute("UPDATE ccm.org_limits SET per_user_hourly_sends = 1 WHERE org_id = %s", (org,))
    c = api(o)
    ev = new_event(c)
    person(su, org, "r1@x.test")
    person(su, org, "r2@x.test")
    invite(c, ev, tags=["club"])
    c.post(f"/api/events/{ev['event_id']}/publish")
    assert send(c, ev, 2).status_code == 202
    assert sorted(process(org)) == ["queued", "retry"]
    rows = su.execute("SELECT * FROM ccm.event_mailings WHERE event_id = %s AND status = 'pending'", (ev["event_id"],)).fetchall()
    assert len(rows) == 1 and rows[0]["last_error"] == "limit_reached:user_rate" and rows[0]["next_attempt_at"] > datetime.now(timezone.utc)
    assert process(org) == []                                  # nicht vor dem nächsten Versuch


def test_suppressed_and_removed_contacts(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    ev = new_event(c)
    person(su, org, "ok@x.test")
    gone = person(su, org, "gone@x.test")
    person(su, org, "sup@x.test")
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,'sup@x.test'), 'hard_bounce', 'all')",
               (org, org))
    invite(c, ev, tags=["club"])
    c.post(f"/api/events/{ev['event_id']}/publish")
    assert c.get(f"/api/events/{ev['event_id']}/send-check").json()["skipped"] == {"suppressed": 1}
    assert send(c, ev, 2).status_code == 202
    su.execute("DELETE FROM ccm.contacts WHERE contact_id = %s", (gone,))           # Kontakt gelöscht -> Einladung entfällt
    assert process(org) == ["queued"]
    assert [i["email_norm"] for i in invitees(su, ev)] == ["ok@x.test", "sup@x.test"]


# ------------------------------------------------------------------ Erinnerungen, Absage
def test_reminders_idempotent(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    start = datetime.now(timezone.utc) + timedelta(hours=23)
    ev = new_event(c, starts_at=iso(start), ends_at=iso(start + timedelta(hours=2)), reminder_offsets=[24, 168])
    for e in ("acc@x.test", "ten@x.test", "dec@x.test", "late@x.test"):
        person(su, org, e)
    invite(c, ev, tags=["club"])
    assert c.post(f"/api/events/{ev['event_id']}/publish").status_code == 200
    rows = {i["email_norm"]: i for i in invitees(su, ev)}
    for e, st, ago in (("acc@x.test", "accepted", "2 hours"), ("ten@x.test", "tentative", "2 hours"),
                       ("dec@x.test", "declined", "2 hours"), ("late@x.test", "accepted", "10 minutes")):
        su.execute("UPDATE ccm.event_invitees SET status = %s, responded_at = now() - %s::interval WHERE invitee_id = %s",
                   (st, ago, rows[e]["invitee_id"]))
    with connect("ccm_worker") as w:
        n1 = w.execute("SELECT ccm.event_schedule_reminders() AS n").fetchone()["n"]
        n2 = w.execute("SELECT ccm.event_schedule_reminders() AS n").fetchone()["n"]
    mine = su.execute("SELECT * FROM ccm.event_mailings WHERE event_id = %s AND kind = 'reminder'", (ev["event_id"],)).fetchall()
    assert n1 >= 1 and n2 == 0 and len(mine) == 1
    assert mine[0]["idem_key"] == f"evrem:{ev['event_id']}:24:{rows['acc@x.test']['invitee_id']}" and mine[0]["offset_hours"] == 24
    # mit „vielleicht“
    assert c.patch(f"/api/events/{ev['event_id']}", json={"reminder_include_tentative": True}).status_code == 200
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.event_schedule_reminders()")
    assert su.execute("SELECT count(*) AS n FROM ccm.event_mailings WHERE event_id = %s AND kind = 'reminder'",
                      (ev["event_id"],)).fetchone()["n"] == 2
    assert sorted(process(org)) == ["queued", "queued"]
    subj = su.execute("""SELECT m.subject, m.body_html FROM ccm.event_mailings x JOIN ccm.messages m USING (message_id)
                          WHERE x.event_id = %s AND x.kind = 'reminder' AND x.invitee_id = %s""",
                      (ev["event_id"], rows["acc@x.test"]["invitee_id"])).fetchone()
    assert subj["subject"].startswith("Reminder: ") and "attending" in subj["body_html"]
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.event_schedule_reminders() AS n").fetchone()["n"] == 0
    assert process(org) == []


def test_cancel_with_notification(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    ev = new_event(c)
    for e in ("a@x.test", "t@x.test", "d@x.test", "p@x.test"):
        person(su, org, e)
    invite(c, ev, tags=["club"])
    c.post(f"/api/events/{ev['event_id']}/publish")
    rows = {i["email_norm"]: i for i in invitees(su, ev)}
    pc = public_client()
    pc.post(f"/e/{org}/{tok(org, rows['a@x.test'])}", data={"status": "accepted"})
    pc.post(f"/e/{org}/{tok(org, rows['t@x.test'])}", data={"status": "tentative"})
    pc.post(f"/e/{org}/{tok(org, rows['d@x.test'])}", data={"status": "declined"})
    assert send(c, ev, 1).status_code == 202                  # nur p@ (noch ohne Antwort), bleibt offen
    r = c.post(f"/api/events/{ev['event_id']}/cancel", json={"notify": True, "reason": "Unwetter"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and r.json()["result"]["notified"] == 2
    assert c.post(f"/api/events/{ev['event_id']}/cancel", json={"notify": True}).json()["result"]["replay"] is True
    ms = su.execute("SELECT kind, status, last_error FROM ccm.event_mailings WHERE event_id = %s ORDER BY kind", (ev["event_id"],)).fetchall()
    assert [(m["kind"], m["status"]) for m in ms].count(("cancellation", "pending")) == 2
    assert ("invitation", "skipped", "event_cancelled") in [(m["kind"], m["status"], m["last_error"]) for m in ms]
    assert sorted(process(org)) == ["queued", "queued"]
    body = su.execute("""SELECT m.subject, m.body_html FROM ccm.event_mailings x JOIN ccm.messages m USING (message_id)
                          WHERE x.event_id = %s AND x.kind = 'cancellation' LIMIT 1""", (ev["event_id"],)).fetchone()
    assert body["subject"].startswith("Cancelled: ") and "Unwetter" in body["body_html"]
    r = pc.post(f"/e/{org}/{tok(org, rows['p@x.test'])}", data={"status": "accepted"})
    assert r.status_code == 409 and "cancelled" in r.text
    assert c.patch(f"/api/events/{ev['event_id']}", json={"title": "Neu"}).status_code == 409
    # api(o, "viewer") stuft denselben Benutzer herab – daher zuletzt
    assert api(o, "viewer").post(f"/api/events/{ev['event_id']}/cancel", json={"notify": True}).status_code == 403


# ------------------------------------------------------------------ Board, Bearbeitung, Export
def test_manual_edit_board_and_export(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    ev = new_event(c, capacity=1)
    person(su, org, "x1@x.test", first="=HYPERLINK(\"http://evil\")")
    person(su, org, "x2@x.test")
    invite(c, ev, tags=["club"])
    rows = {i["email_norm"]: i for i in invitees(su, ev)}
    r = c.patch(f"/api/events/{ev['event_id']}/invitees/{rows['x1@x.test']['invitee_id']}",
                json={"status": "accepted", "plus_ones": 0, "comment": "-1+2 @cmd"})
    assert r.status_code == 200 and r.json()["status"] == "accepted" and r.json()["response_by"] == "organiser"
    # Übersteuerung über die Kapazität ist dem Veranstalter erlaubt
    assert c.patch(f"/api/events/{ev['event_id']}/invitees/{rows['x2@x.test']['invitee_id']}",
                   json={"status": "accepted"}).json()["status"] == "accepted"
    assert c.patch(f"/api/events/{ev['event_id']}/invitees/{rows['x2@x.test']['invitee_id']}",
                   json={"status": "bogus"}).status_code == 422
    assert c.patch(f"/api/events/{ev['event_id']}/invitees/{rows['x2@x.test']['invitee_id']}",
                   json={"plus_ones": 3}).status_code == 422                 # allow_plus_ones = 1
    a = su.execute("SELECT * FROM ccm.audit WHERE action = 'event.response_edited' AND org_id = %s", (org,)).fetchall()
    assert len(a) == 2 and a[0]["user_id"] == o["user"] and "@" not in json.dumps(a[0]["details"])
    board = c.get(f"/api/events/{ev['event_id']}/invitees?status=accepted").json()
    assert len(board["items"]) == 2 and board["counts"]["accepted"] == 2 and board["counts"]["seats_taken"] == 2
    assert c.get(f"/api/events/{ev['event_id']}/invitees?q=x1").json()["items"][0]["email"] == "x1@x.test"
    first = c.get(f"/api/events/{ev['event_id']}/invitees?limit=1").json()
    assert len(first["items"]) == 1 and first["next_cursor"]
    second = c.get(f"/api/events/{ev['event_id']}/invitees?limit=1&cursor={first['next_cursor']}").json()
    assert second["items"][0]["invitee_id"] != first["items"][0]["invitee_id"]
    exp = c.get(f"/api/events/{ev['event_id']}/export.csv")
    assert exp.status_code == 200 and exp.headers["content-type"].startswith("text/csv")
    text = exp.content.decode("utf-8-sig")
    assert text.splitlines()[0] == "name,email,status,plus_ones,comment,responded_at,response_by,invited_at"
    assert "'=HYPERLINK" in text and "'-1+2 @cmd" in text and "\n=HYPERLINK" not in text
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE action = 'event.exported' AND org_id = %s", (org,)).fetchone()["n"] == 1
    # entfernen
    assert c.delete(f"/api/events/{ev['event_id']}/invitees/{rows['x2@x.test']['invitee_id']}").status_code == 204
    assert c.delete(f"/api/events/{ev['event_id']}/invitees/{rows['x2@x.test']['invitee_id']}").status_code == 404
    # bereits eingeladen wird nicht doppelt angelegt
    assert invite(c, ev, tags=["club"]) == {"added": 1, "already_invited": 1, "total": 2}


def test_input_selection(su, api):
    o = mk(su)
    c = api(o)
    ev = new_event(c)
    gid = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Vorstand') RETURNING group_id",
                     (o["org"],)).fetchone()["group_id"]
    k = person(su, o["org"], "g@x.test", tags=())
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (o["org"], gid, k))
    assert invite(c, ev, group_ids=[str(gid)])["added"] == 1
    assert c.post(f"/api/events/{ev['event_id']}/invitees", json={}).status_code == 422
    assert c.post(f"/api/events/{ev['event_id']}/invitees", json={"group_ids": [str(uuid.uuid4())]}).status_code == 422
    assert c.post(f"/api/events/{ev['event_id']}/invitees", json={"contact_ids": ["nope"]}).status_code == 422
    assert c.post(f"/api/events/{ev['event_id']}/invitees", json={"tags": ["x" * 41]}).status_code == 422


def test_migration_rerunnable(su):
    import pathlib
    sql = pathlib.Path(__file__).resolve().parent.parent / "sql" / "080_events.sql"
    su.execute(sql.read_text(encoding="utf-8"))
    su.execute(sql.read_text(encoding="utf-8"))
    # Später laufende Migrationen erneut anwenden (wie im Betrieb gilt die jeweils letzte Fassung der Funktionen)
    for f in sorted(sql.parent.glob("*.sql")):
        if f.name > "080_events.sql":
            su.execute(f.read_text(encoding="utf-8"))
    # Platzhalter überschreibt die echte Tariffunktion (090) nicht: unbekannte Organisation -> false
    assert su.execute("SELECT ccm.org_feature('x', 'events') AS ok").fetchone()["ok"] is False
