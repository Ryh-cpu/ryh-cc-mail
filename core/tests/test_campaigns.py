"""Strang Kampagnen/Planung: Marketing-Sperre, Einwilligungsfilter, Testmodus, Idempotenz, geplanter Versand (not_before),
Newsletter-Mail (List-Unsubscribe One-Click, Abmeldelink, Impressum), Mandantentrennung, Rechte, Statistik.
Resend wird nur gemockt (httpx.MockTransport)."""
from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import psycopg
import pytest

from .conftest import add_test_recipient, connect, make_org

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Nach jedem Test alle Mandanten sperren: offene Jobs dieser Tests werden von späteren claim_jobs-Aufrufen nie vergeben."""
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


# ------------------------------------------------------------------ Hilfen
def mk(su, mode: str = "live", marketing: bool = True, legal: bool = True) -> dict:
    o = make_org(su, f"c-{uuid.uuid4().hex[:10]}", mode=mode)
    su.execute("UPDATE ccm.orgs SET marketing_enabled = %s, legal_name = %s, legal_address = %s WHERE org_id = %s",
               (marketing, "Netzwerk e.V." if legal else None, "Hauptstr. 1, 10115 Berlin" if legal else None, o["org"]))
    return o


def person(su, org: str, email: str, tags=("news",), first="Lan", locale=None) -> uuid.UUID:
    return su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, tags, locale)
                         VALUES (%s,%s,%s,%s,'member',%s,%s) RETURNING contact_id""",
                      (org, email, email.lower(), first, list(tags), locale)).fetchone()["contact_id"]


def consent(su, org: str, cid, status: str = "granted", method: str = "double_opt_in", at: datetime | None = None):
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method, at) VALUES (%s,%s,'marketing',%s,%s,%s)""",
               (org, cid, status, method, at or datetime.now(timezone.utc)))


def suppress(su, org: str, email: str, scope: str = "marketing", reason: str = "unsubscribed"):
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,%s), %s, %s)",
               (org, org, email.lower(), reason, scope))


def subscriber(su, org: str, email: str, **kw) -> uuid.UUID:
    cid = person(su, org, email, **kw)
    consent(su, org, cid)
    return cid


def create(c, **kw) -> dict:
    body = {"name": "Dezember-News", "subject": "News für {{first_name}}", "preheader": "Kurz notiert",
            "body_html": "<p>Hallo {{first_name}}</p><script>x</script>", "audience": {"tags": ["news"]}}
    body.update(kw)
    r = c.post("/api/campaigns", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def check(c, camp: dict) -> dict:
    r = c.post(f"/api/campaigns/{camp['campaign_id']}/check")
    assert r.status_code == 200, r.text
    return r.json()


def send(c, camp: dict, count: int | None = None, key=None, version=None):
    if count is None:
        count = check(c, camp)["recipient_count"]
    return c.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(key or uuid.uuid4())},
                  json={"confirm": {"version": version or camp["version"], "recipient_count": count}})


def codes(blockers) -> set:
    return {b["code"] for b in blockers}


def camp_jobs(su, camp) -> list[dict]:
    return su.execute("SELECT * FROM ccm.send_jobs WHERE campaign_id = %s ORDER BY recipient_norm", (camp["campaign_id"],)).fetchall()


def claim(org: str) -> list[dict]:
    with connect("ccm_worker") as w:
        return [j for j in w.execute("SELECT * FROM ccm.claim_jobs(50, '1 minute')").fetchall() if j["org_id"] == org]


def as_app(org: str):
    c = connect("ccm_app")
    c.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return c


# ------------------------------------------------------------------ Freischaltung und Sperren
def test_marketing_locked_when_flag_false(su, api):
    o = mk(su, marketing=False)
    ca = api(o)
    f = ca.get("/api/campaigns/features").json()
    assert f["enabled"] is False and f["reason"] == "marketing_requires_consent"
    assert f["tracking"] == {"opens": False, "clicks": False}
    subscriber(su, o["org"], "m1@x.test")
    add_test_recipient(su, o["org"], "m1@x.test")
    camp = create(ca)
    assert "<script>" not in camp["body_html"]                       # bereinigt
    chk = check(ca, camp)
    assert chk["recipient_count"] == 1 and "marketing_locked" in codes(chk["blockers"])
    r = send(ca, camp, 1)
    assert r.status_code == 403 and r.json()["error"] == "marketing_locked"
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/test", json={})
    assert r.status_code == 403 and r.json()["error"] == "marketing_locked"
    assert camp_jobs(su, camp) == []
    # Reguläre Nachrichten mit classification=marketing bleiben gesperrt, auch wenn Marketing freigeschaltet ist
    su.execute("UPDATE ccm.orgs SET marketing_enabled = true WHERE org_id = %s", (o["org"],))
    cid = su.execute("SELECT contact_id FROM ccm.contacts WHERE org_id = %s", (o["org"],)).fetchone()["contact_id"]
    m = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, subject, body_html, recipient_contact_ids)
                      VALUES (%s,%s,'individual','marketing','Promo','<p>x</p>',%s) RETURNING message_id, version""",
                   (o["org"], o["user"], [cid])).fetchone()
    with as_app(o["org"]) as c, pytest.raises(psycopg.Error, match="ccm:marketing_locked"):
        c.execute("SELECT ccm.enqueue_message(%s,%s,%s,%s,%s,1,'marketing','fp',NULL)",
                  (o["org"], o["user"], m["message_id"], uuid.uuid4(), m["version"]))
    assert ca.get("/api/campaigns/features").json()["enabled"] is True


def test_legal_info_required(su, api):
    o = mk(su, legal=False)
    ca = api(o)
    subscriber(su, o["org"], "l1@x.test")
    camp = create(ca)
    assert "legal_info_missing" in codes(check(ca, camp)["blockers"])
    r = send(ca, camp, 1)
    assert r.status_code == 422 and r.json()["error"] == "send_blocked"
    assert "legal_info_missing" in codes(r.json()["details"]["blockers"])


def test_locked_sending_mode(su, api):
    o = mk(su, mode="internal_only")
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (o["org"],))
    ca = api(o)
    assert ca.get("/api/campaigns/features").json()["reason"] == "sending_locked"
    subscriber(su, o["org"], "lk@x.test")
    add_test_recipient(su, o["org"], "lk@x.test")
    r = send(ca, create(ca), 1)
    assert r.status_code == 403 and r.json()["error"] == "sending_locked"


# ------------------------------------------------------------------ Einwilligung und Sperrliste
def test_consent_filter(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "ok@x.test")
    person(su, org, "none@x.test")                                    # keine Einwilligung
    wd = person(su, org, "wd@x.test")                                 # erteilt, später widerrufen
    consent(su, org, wd, "granted", at=datetime.now(timezone.utc) - timedelta(days=2))
    consent(su, org, wd, "withdrawn", "manual_withdrawal", at=datetime.now(timezone.utc) - timedelta(days=1))
    subscriber(su, org, "sup@x.test")
    suppress(su, org, "sup@x.test", "marketing")                      # abgemeldet (Marketing)
    subscriber(su, org, "supall@x.test")
    suppress(su, org, "supall@x.test", "all", "hard_bounce")          # gesperrt (alles)
    pend = person(su, org, "pend@x.test")
    consent(su, org, pend, "pending")
    subscriber(su, org, "other@x.test", tags=("other",))              # nicht in der Auswahl
    g = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Mitglieder') RETURNING group_id", (org,)).fetchone()["group_id"]
    grp = subscriber(su, org, "grp@x.test", tags=())
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (org, g, grp))

    pv = ca.post("/api/campaigns/audience/preview", json={"tags": ["news"]}).json()
    assert pv["recipient_count"] == 1 and [s["email"] for s in pv["sample"]] == ["ok@x.test"]
    assert pv["matching"] == 6 and pv["excluded_no_consent_or_suppressed"] == 5

    camp = create(ca, audience={"tags": ["news"], "group_ids": [str(g)]})
    chk = check(ca, camp)
    assert chk["recipient_count"] == 2 and chk["blockers"] == []
    assert chk["audience"] == {"matching": 7, "eligible": 2, "excluded_no_consent_or_suppressed": 5, "excluded_test_mode": 0}
    r = send(ca, camp, 2)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "sending" and r.json()["progress"]["total"] == 2
    assert [j["recipient_norm"] for j in camp_jobs(su, camp)] == ["grp@x.test", "ok@x.test"]
    rc = su.execute("SELECT email_norm, message_id FROM ccm.message_recipients WHERE campaign_id = %s", (camp["campaign_id"],)).fetchall()
    assert {r_["email_norm"] for r_ in rc} == {"grp@x.test", "ok@x.test"} and all(r_["message_id"] is None for r_ in rc)


def test_internal_only_restricts_to_test_recipients(su, api):
    o = mk(su, mode="internal_only")
    ca = api(o)
    subscriber(su, o["org"], "t1@x.test")
    subscriber(su, o["org"], "ext@x.test")
    add_test_recipient(su, o["org"], "t1@x.test")
    camp = create(ca)
    chk = check(ca, camp)
    assert chk["recipient_count"] == 1 and chk["audience"]["excluded_test_mode"] == 1
    assert send(ca, camp, 1).status_code == 202
    assert [j["recipient_norm"] for j in camp_jobs(su, camp)] == ["t1@x.test"]


def test_test_send_only_to_test_recipients(su, api):
    o = mk(su, mode="internal_only")
    from ccm.security import seal
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_k", str(o["sender"])), o["sender"]))
    ca = api(o)
    add_test_recipient(su, o["org"], "tester@x.test")
    camp = create(ca, audience={"tags": []})
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/test", json={"emails": ["someone@x.test"]})
    assert r.status_code == 422 and "recipient_not_allowed_in_test_mode" in codes(r.json()["details"]["blockers"])
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/test", json={})
    assert r.status_code == 202 and r.json()["queued"] == 1
    jobs = claim(o["org"])
    assert len(jobs) == 1 and jobs[0]["kind"] == "campaign"
    from ccm import worker
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (o["org"],))
        payload, _ = worker.build_payload(w.cursor(), jobs[0])
    assert payload["subject"].startswith("[Test] ") and payload["to"] == ["tester@x.test"]
    assert "List-Unsubscribe" in payload["headers"]
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}").json()["status"] == "draft"   # Testversand ändert nichts


# ------------------------------------------------------------------ Idempotenz
def test_campaign_idempotency(su, api):
    o = mk(su)
    ca = api(o)
    subscriber(su, o["org"], "i1@x.test")
    c1, c2 = create(ca), create(ca, name="Zweite")
    key = uuid.uuid4()
    r1 = send(ca, c1, 1, key)
    assert r1.status_code == 202 and r1.json()["replay"] is False
    r2 = send(ca, c1, 1, key)                                          # Doppelklick / Netzwerkwiederholung
    assert r2.status_code == 202 and r2.json()["replay"] is True
    r3 = send(ca, c2, 1, key)                                          # anderer Entwurf, gleicher Schlüssel
    assert r3.status_code == 409 and r3.json()["error"] == "idempotency_key_reused"
    r4 = send(ca, c1, 1)                                               # neuer Schlüssel, schon gestartet
    assert r4.status_code == 409 and r4.json()["error"] == "already_sent"
    r5 = send(ca, c2, 5)                                               # Zahl stimmt nicht
    assert r5.status_code == 409 and r5.json()["error"] == "confirm_mismatch"
    assert len(camp_jobs(su, c1)) == 1 and camp_jobs(su, c2) == []
    assert ca.post(f"/api/campaigns/{c2['campaign_id']}/send", json={"confirm": {"version": 1, "recipient_count": 1}}).status_code == 422


def test_daily_cap_rejects_large_campaign(su, api):
    o = mk(su)
    su.execute("UPDATE ccm.org_limits SET contract_daily_cap = 2 WHERE org_id = %s", (o["org"],))
    ca = api(o)
    for i in range(3):
        subscriber(su, o["org"], f"cap{i}@x.test")
    camp = create(ca)
    chk = check(ca, camp)
    lr = [b for b in chk["blockers"] if b["code"] == "limit_reached"][0]
    assert lr["exceeds_daily_cap"] is True and lr["required"] == 3 and lr["daily_cap"] == 2
    r = send(ca, camp, 3)
    assert r.status_code == 429 and r.json()["error"] == "limit_reached" and r.json()["details"]["exceeds_daily_cap"] is True


# ------------------------------------------------------------------ Geplanter Versand regulärer Nachrichten
def test_scheduled_message_respects_not_before(su, api):
    o = mk(su, mode="internal_only", marketing=False)
    org = o["org"]
    ca = api(o)
    cid = person(su, org, "sch@x.test")
    add_test_recipient(su, org, "sch@x.test")
    m = ca.post("/api/messages", json={"mode": "individual"}).json()
    m = ca.patch(f"/api/messages/{m['message_id']}", json={
        "version": m["version"], "classification": "regular", "declaration_regular": True, "subject": "Termin",
        "body_html": "<p>Hallo</p>", "recipients": {"contact_ids": [str(cid)]}}).json()
    chk = ca.post(f"/api/messages/{m['message_id']}/check").json()
    assert chk["blockers"] == []
    conf = {"version": chk["version"], "recipient_count": 1, "classification": "regular",
            "accept_warnings": [w["code"] for w in chk["warnings"]]}
    url = f"/api/messages/{m['message_id']}/schedule"
    too_far = (datetime.now(timezone.utc) + timedelta(days=31)).isoformat()
    r = ca.post(url, headers={"Idempotency-Key": str(uuid.uuid4())}, json={"send_at": too_far, "confirm": conf})
    assert r.status_code == 422 and r.json()["details"]["fields"]["send_at"] == "out_of_range"
    r = ca.post(url, headers={"Idempotency-Key": str(uuid.uuid4())}, json={"send_at": "2026-01-01T10:00:00", "confirm": conf})
    assert r.status_code == 422                                         # ohne Zeitzone
    when = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
    key = str(uuid.uuid4())
    r = ca.post(url, headers={"Idempotency-Key": key}, json={"send_at": when, "confirm": conf})
    assert r.status_code == 202, r.text
    assert r.json()["state"] == "queued" and r.json()["scheduled_for"]
    r2 = ca.post(url, headers={"Idempotency-Key": key}, json={"send_at": when, "confirm": conf})
    assert r2.status_code == 202                                        # Wiederholung, kein zweites Einreihen
    assert len(su.execute("SELECT 1 FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchall()) == 1
    assert m["message_id"] in [x["message_id"] for x in ca.get("/api/scheduled/messages").json()["items"]]
    assert ca.get(f"{url}").json()["scheduled_for"] is not None
    assert claim(org) == []                                             # vor send_at nicht vergebbar
    # Limits zählen beim Einreihen
    assert ca.get("/api/org/usage").json()["today"]["sent"] == 1
    # Abbrechen = bestehendes Cancel
    r = ca.post(f"/api/messages/{m['message_id']}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"

    # Zweite Nachricht direkt über die Datenbankfunktion; nach Ablauf von not_before vergebbar
    m2 = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                                recipient_contact_ids) VALUES (%s,%s,'individual','regular',true,'S','<p>x</p>',%s)
                       RETURNING message_id, version""", (org, o["user"], [cid])).fetchone()
    with as_app(org) as c:
        c.execute("SELECT ccm.enqueue_message_at(%s,%s,%s,%s,%s,1,'regular','fp',NULL, now() + interval '1 hour')",
                  (org, o["user"], m2["message_id"], uuid.uuid4(), m2["version"]))
        with pytest.raises(psycopg.Error, match="out_of_range"):
            m3 = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                                        recipient_contact_ids) VALUES (%s,%s,'individual','regular',true,'S','<p>x</p>',%s)
                               RETURNING message_id, version""", (org, o["user"], [cid])).fetchone()
            c.execute("SELECT ccm.enqueue_message_at(%s,%s,%s,%s,%s,1,'regular','fp',NULL, now() + interval '40 days')",
                      (org, o["user"], m3["message_id"], uuid.uuid4(), m3["version"]))
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (m3["message_id"],)).fetchone()["state"] == "draft"
    assert claim(org) == []
    su.execute("UPDATE ccm.send_jobs SET not_before = now() - interval '1 second', next_attempt_at = now() - interval '1 second' "
               "WHERE message_id = %s", (m2["message_id"],))
    jobs = claim(org)
    assert [j["message_id"] for j in jobs] == [m2["message_id"]]


# ------------------------------------------------------------------ Newsletter-Mail
def test_campaign_payload_headers_footer_and_mocked_send(su, api):
    o = mk(su)
    org = o["org"]
    from ccm import resend, worker
    from ccm.security import seal
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_test_key", str(o["sender"])), o["sender"]))
    ca = api(o)
    subscriber(su, org, "de@x.test", first="<b>Lan</b>", locale="de")
    gone = subscriber(su, org, "gone@x.test")
    camp = create(ca, subject="News für {{first_name}}", locale_variants={"vi": {"subject": "Tin tức"}})
    assert send(ca, camp, 2).status_code == 202
    jobs = sorted(claim(org), key=lambda j: j["recipient_norm"])
    assert [j["recipient_norm"] for j in jobs] == ["de@x.test", "gone@x.test"]
    assert all(j["kind"] == "campaign" and j["message_id"] is None for j in jobs)
    consent(su, org, gone, "withdrawn", "unsubscribe")                 # Widerruf nach dem Einreihen
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        payload, key = worker.build_payload(w.cursor(), jobs[0])
        with pytest.raises(LookupError, match="consent_withdrawn"):
            worker.build_payload(w.cursor(), jobs[1])
    assert key == "re_test_key"
    h = payload["headers"]
    assert h["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert h["List-Unsubscribe"].startswith("<https://") and f"/u/{org}/marketing/" in h["List-Unsubscribe"]
    link = h["List-Unsubscribe"][1:-1]
    assert link in payload["html"] and link in payload["text"]          # sichtbarer Abmeldelink
    assert "Abmelden" in payload["html"]                                # Sprache des Kontakts
    assert "Netzwerk e.V." in payload["html"] and "Hauptstr. 1" in payload["html"] and "Netzwerk e.V." in payload["text"]
    assert "Kurz notiert" in payload["html"] and "display:none" in payload["html"]   # Vorschauzeile
    assert "&lt;b&gt;Lan&lt;/b&gt;" in payload["html"] and "<b>Lan</b>" not in payload["html"]
    assert payload["subject"] == "News für <b>Lan</b>"
    assert h["Message-ID"] == f"<ccm-{jobs[0]['job_id']}@notify.{org}.test>"
    assert payload["to"][0].endswith("<de@x.test>")
    assert not {"open_tracking", "click_tracking"} & set(payload)      # keine Öffnungs-/Klickmessung

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["Idempotency-Key"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "re_mock_1"})
    outcome, pid, err = resend.send(key, payload, jobs[0]["provider_key"], transport=httpx.MockTransport(handler))
    assert (outcome, pid, err) == ("sent", "re_mock_1", None)
    assert seen["key"] == f"ccm-{jobs[0]['job_id']}" and seen["body"]["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.job_result(%s,'sent',%s,NULL,NULL)", (jobs[0]["job_id"], pid))
        w.execute("SELECT ccm.job_result(%s,'failed',NULL,'consent_withdrawn',NULL)", (jobs[1]["job_id"],))
        assert w.execute("SELECT ccm.refresh_campaign(%s) AS d", (camp["campaign_id"],)).fetchone()["d"] is True
    c = ca.get(f"/api/campaigns/{camp['campaign_id']}").json()
    assert c["status"] == "sent" and c["stats"]["sent"] == 1 and c["stats"]["suppressed"] == 1 and c["stats"]["failed"] == 0


def test_preview_renders_variant(su, api):
    o = mk(su)
    ca = api(o)
    subscriber(su, o["org"], "vi@x.test", locale="vi")
    camp = create(ca, locale_variants={"vi": {"subject": "Tin tức {{first_name}}", "body_html": "<p>Xin chào</p>"}})
    p = ca.post(f"/api/campaigns/{camp['campaign_id']}/preview", json={}).json()
    assert p["locale"] == "vi" and p["subject"] == "Tin tức Lan" and "Xin chào" in p["html"] and "Hủy đăng ký" in p["html"]
    p = ca.post(f"/api/campaigns/{camp['campaign_id']}/preview", json={"locale": "en"}).json()
    assert p["subject"] == "News für Lan" and "Unsubscribe" in p["html"]


# ------------------------------------------------------------------ Planung von Kampagnen
def test_scheduled_campaign_evaluates_consent_at_start(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "s1@x.test")
    k2 = subscriber(su, org, "s2@x.test")
    camp = create(ca)
    when = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(microsecond=0).isoformat()
    key = str(uuid.uuid4())
    body = {"send_at": when, "confirm": {"version": camp["version"], "recipient_count": 2}}
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule", headers={"Idempotency-Key": key}, json=body)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "scheduled" and r.json()["replay"] is False
    assert ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule", headers={"Idempotency-Key": key}, json=body).json()["replay"] is True
    assert ca.patch(f"/api/campaigns/{camp['campaign_id']}", json={"version": camp["version"], "name": "x"}).status_code == 409
    with connect("ccm_worker") as w:
        assert camp["campaign_id"] not in [d["campaign_id"] for d in w.execute("SELECT * FROM ccm.due_campaigns(100)").fetchall()]
    assert camp_jobs(su, camp) == []
    consent(su, org, k2, "withdrawn", "unsubscribe")                    # Abmeldung vor dem Termin
    su.execute("UPDATE ccm.campaigns SET scheduled_at = now() - interval '1 minute' WHERE campaign_id = %s", (camp["campaign_id"],))
    with connect("ccm_worker") as w:
        r = w.execute("SELECT ccm.start_scheduled_campaign(%s) AS r", (camp["campaign_id"],)).fetchone()["r"]
    assert r["status"] == "sending" and r["recipients"] == 1
    assert [j["recipient_norm"] for j in camp_jobs(su, camp)] == ["s1@x.test"]

    # Zielgruppe seit der Bestätigung gewachsen -> zurück in den Entwurf mit Fehler, kein Versand
    c2 = create(ca, name="Zwei")
    r = ca.post(f"/api/campaigns/{c2['campaign_id']}/schedule", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"send_at": when, "confirm": {"version": c2["version"], "recipient_count": 1}})
    assert r.status_code == 202, r.text
    subscriber(su, org, "s3@x.test")
    su.execute("UPDATE ccm.campaigns SET scheduled_at = now() - interval '1 minute' WHERE campaign_id = %s", (c2["campaign_id"],))
    with connect("ccm_worker") as w:
        r = w.execute("SELECT ccm.start_scheduled_campaign(%s) AS r", (c2["campaign_id"],)).fetchone()["r"]
    assert r == {"status": "draft", "error": "confirm_mismatch"}
    g = ca.get(f"/api/campaigns/{c2['campaign_id']}").json()
    assert g["status"] == "draft" and g["last_error"]["code"] == "confirm_mismatch" and camp_jobs(su, c2) == []

    # Planung zurücknehmen
    c3 = create(ca, name="Drei")
    r = ca.post(f"/api/campaigns/{c3['campaign_id']}/schedule", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"send_at": when, "confirm": {"version": c3["version"], "recipient_count": 2}})
    assert r.status_code == 202, r.text
    assert ca.post(f"/api/campaigns/{c3['campaign_id']}/unschedule").json()["status"] == "draft"
    assert ca.post(f"/api/campaigns/{c3['campaign_id']}/unschedule").status_code == 409


def test_pause_resume_cancel(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    for i in range(3):
        subscriber(su, org, f"p{i}@x.test")
    a = create(ca)
    assert send(ca, a, 3).status_code == 202
    assert ca.post(f"/api/campaigns/{a['campaign_id']}/pause").json()["status"] == "paused"
    assert claim(org) == []                                             # pausiert: nichts vergeben
    assert ca.post(f"/api/campaigns/{a['campaign_id']}/resume").json()["status"] == "sending"
    assert len(claim(org)) == 3

    b = create(ca, name="B")
    with as_app(org) as c:
        before = c.execute("SELECT used_today FROM ccm.effective_limits(%s)", (org,)).fetchone()["used_today"]
    assert send(ca, b, 3).status_code == 202
    r = ca.post(f"/api/campaigns/{b['campaign_id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled" and r.json()["progress"]["cancelled"] == 3
    with as_app(org) as c:
        assert c.execute("SELECT used_today FROM ccm.effective_limits(%s)", (org,)).fetchone()["used_today"] == before
    assert ca.post(f"/api/campaigns/{b['campaign_id']}/cancel").status_code == 409
    assert ca.delete(f"/api/campaigns/{b['campaign_id']}").status_code == 409


# ------------------------------------------------------------------ Mandantentrennung und Rechte
def test_tenant_isolation(su, api):
    a, b = mk(su), mk(su)
    subscriber(su, a["org"], "iso@x.test")
    subscriber(su, b["org"], "iso@x.test")
    ca, cb = api(a), api(b)
    camp = create(ca)
    cid = camp["campaign_id"]
    assert cb.get(f"/api/campaigns/{cid}").status_code == 404
    assert cb.patch(f"/api/campaigns/{cid}", json={"version": 1, "name": "x"}).status_code == 404
    assert cb.post(f"/api/campaigns/{cid}/check").status_code == 404
    assert send(cb, camp, 1).status_code == 404
    assert cb.get(f"/api/campaigns/{cid}/stats").status_code == 404
    assert cb.get(f"/api/campaigns/{cid}/recipients").status_code == 404
    assert cb.post(f"/api/campaigns/{cid}/cancel").status_code == 404
    assert cb.delete(f"/api/campaigns/{cid}").status_code == 404
    assert cb.get("/api/campaigns").json()["items"] == []
    ga = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'A') RETURNING group_id", (a["org"],)).fetchone()["group_id"]
    r = cb.post("/api/campaigns", json={"name": "x", "audience": {"group_ids": [str(ga)]}})
    assert r.status_code == 422 and r.json()["details"]["fields"]["audience"] == "group_not_found"
    with as_app(b["org"]) as c:
        for q in ("SELECT ccm.campaign_check(%s,%s,%s)", "SELECT ccm.campaign_stats(%s,%s,'UTC')"):
            args = (a["org"], a["user"], cid) if "check" in q else (a["org"], cid)
            with pytest.raises(psycopg.Error, match="ccm:forbidden"):
                c.execute(q, args)
        try:                                    # fremder Mandant: leer oder Fehler, nie Daten
            rows = c.execute("SELECT * FROM ccm.marketing_audience(%s, '{}'::uuid[], ARRAY['news'])", (a["org"],)).fetchall()
        except psycopg.Error:
            rows = []
        assert rows == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE ccm.campaigns SET status = 'sending'")
        assert c.execute("SELECT count(*) AS n FROM ccm.campaigns").fetchone()["n"] == 0
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT ccm.campaign_start(%s,%s,%s,1,true,NULL)", (a["org"], a["user"], cid))


def test_roles(su, api):
    o = mk(su)
    subscriber(su, o["org"], "r1@x.test")
    owner = api(o, "owner")
    camp = create(owner)
    v = api(o, "viewer")
    assert v.get("/api/campaigns").status_code == 200
    assert v.get(f"/api/campaigns/{camp['campaign_id']}").status_code == 200
    assert v.get("/api/stats/overview").status_code == 200
    assert v.post("/api/campaigns", json={"name": "x"}).status_code == 403
    assert v.patch(f"/api/campaigns/{camp['campaign_id']}", json={"version": 1, "name": "y"}).status_code == 403
    assert send(v, camp, 1).status_code == 403
    assert v.post(f"/api/campaigns/{camp['campaign_id']}/test", json={}).status_code == 403
    assert v.post(f"/api/messages/{uuid.uuid4()}/schedule", headers={"Idempotency-Key": str(uuid.uuid4())}, json={}).status_code == 403
    s = api(o, "sender")
    c2 = create(s, name="Vom Sender")
    assert s.patch(f"/api/campaigns/{c2['campaign_id']}", json={"version": c2["version"], "name": "Neu"}).status_code == 200
    assert "permission_missing" in codes(check(s, camp)["blockers"])
    assert send(s, camp, 1).status_code == 403
    assert s.post(f"/api/campaigns/{camp['campaign_id']}/cancel").status_code == 403
    with as_app(o["org"]) as c:                                         # auch direkt in der Datenbank
        with pytest.raises(psycopg.Error, match="ccm:forbidden"):
            c.execute("SELECT ccm.enqueue_campaign(%s,%s,%s,%s,%s,1,'fp',NULL)", (o["org"], o["user"], camp["campaign_id"], uuid.uuid4(), 1))
    perms = {r["role"]: r["p"] for r in su.execute(
        "SELECT role, array_agg(permission ORDER BY permission) AS p FROM ccm.role_permissions WHERE permission LIKE 'campaigns.%%' "
        "OR permission = 'stats.read' GROUP BY role").fetchall()}
    assert perms["viewer"] == ["campaigns.read", "stats.read"]
    assert perms["sender"] == ["campaigns.read", "campaigns.write", "stats.read"]
    assert perms["admin"] == perms["owner"] == ["campaigns.read", "campaigns.send", "campaigns.write", "stats.read"]


def test_input_validation(su, api):
    o = mk(su)
    ca = api(o)
    assert ca.post("/api/campaigns", json={"name": ""}).status_code == 422
    assert ca.post("/api/campaigns", json={"name": "x", "subject": "a\nb"}).status_code == 422
    assert ca.post("/api/campaigns", json={"name": "x", "locale_variants": {"fr": {"subject": "x"}}}).status_code == 422
    assert ca.post("/api/campaigns", json={"name": "x", "audience": {"tags": ["x" * 41]}}).status_code == 422
    assert ca.post("/api/campaigns", json={"name": "x", "template_id": str(uuid.uuid4())}).status_code == 422
    camp = create(ca)
    assert ca.patch(f"/api/campaigns/{camp['campaign_id']}", json={"name": "y"}).status_code == 422          # version fehlt
    assert ca.patch(f"/api/campaigns/{camp['campaign_id']}", json={"version": 99, "name": "y"}).status_code == 409
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule", headers={"Idempotency-Key": "nope"},
                json={"send_at": datetime.now(timezone.utc).isoformat(), "confirm": {"version": 1, "recipient_count": 0}})
    assert r.status_code == 422
    assert ca.get("/api/stats/overview?from=2026-01-01&to=2025-01-01").status_code == 422
    assert ca.get("/api/stats/overview?tz=Mars/Base").status_code == 422
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}/stats?tz=Nowhere").status_code == 422
    assert ca.get("/api/campaigns?status=bogus").status_code == 422


# ------------------------------------------------------------------ Statistik
def test_stats_from_synthetic_events(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    for e in ("d1", "d2", "b1", "c1"):
        subscriber(su, org, f"{e}@x.test")
    camp = create(ca)
    assert send(ca, camp, 4).status_code == 202
    jobs = {j["recipient_norm"]: j for j in claim(org)}
    with connect("ccm_worker") as w:
        for i, (rcpt, j) in enumerate(sorted(jobs.items())):
            w.execute("SELECT ccm.job_result(%s,'sent',%s,NULL,NULL)", (j["job_id"], f"re_{org}_{i}"))
    pid = {r: f"re_{org}_{i}" for i, r in enumerate(sorted(jobs))}
    ev = [("email.delivered", "d1@x.test", None), ("email.delivered", "d2@x.test", None), ("email.delivered", "c1@x.test", None),
          ("email.bounced", "b1@x.test", True), ("email.complained", "c1@x.test", None)]
    with connect("ccm_app") as c:
        for n, (typ, rcpt, hard) in enumerate(ev):
            c.execute("SELECT ccm.ingest_event(%s,%s,%s,now(),%s,%s,NULL)", (f"ev_{org}_{n}", typ, pid[rcpt], [rcpt], hard))
    d2 = su.execute("SELECT contact_id FROM ccm.contacts WHERE org_id = %s AND email_norm = 'd2@x.test'", (org,)).fetchone()["contact_id"]
    consent(su, org, d2, "withdrawn", "unsubscribe")

    st = ca.get(f"/api/campaigns/{camp['campaign_id']}/stats?tz=UTC").json()
    t = st["totals"]
    assert (t["recipients"], t["sent"], t["delivered"], t["bounced"], t["complained"], t["failed"], t["suppressed"], t["pending"]) == \
        (4, 4, 3, 1, 1, 0, 0, 0)
    assert t["unsubscribes"] == 1 and t["delivery_rate"] == 0.75 and t["bounce_rate"] == 0.25
    today = datetime.now(timezone.utc).date().isoformat()
    day = [d for d in st["series"] if d["date"] == today][0]
    assert day["sent"] == 4 and day["sent_campaigns"] == 4 and day["sent_messages"] == 0 and day["unsubscribes"] == 1
    assert st["tracking"] == {"opens": False, "clicks": False}

    ov = ca.get("/api/stats/overview?tz=UTC").json()
    assert ov["campaigns"]["sent"] == 4 and ov["messages"]["sent"] == 0 and ov["all"]["totals"]["unsubscribes"] == 1
    assert len(ov["all"]["series"]) == 30 and ov["all"]["series"][-1]["date"] == today and ov["all"]["series"][-1]["bounced"] == 1
    # Abmeldungen/Bounce/Beschwerde landen in Sperrliste/Einwilligung -> nächste Zielgruppe ohne b1, c1, d2
    c2 = create(ca, name="Folge")
    assert check(ca, c2)["recipient_count"] == 1
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.refresh_campaign(%s) AS d", (camp["campaign_id"],)).fetchone()["d"] is True
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}").json()["stats"]["delivered"] == 3
    # anderer Mandant sieht nichts davon
    other = mk(su)
    assert api(other).get("/api/stats/overview?tz=UTC").json()["campaigns"]["sent"] == 0


def test_migration_rerunnable(su):
    """030 darf erneut laufen (Bereitstellung spielt alle Migrationen ein); Vertrag von claim_jobs bleibt."""
    import pathlib
    sql = pathlib.Path(__file__).resolve().parent.parent / "sql" / "030_campaigns.sql"
    su.execute(sql.read_text(encoding="utf-8"))
    # spätere Migrationen ersetzen Funktionen aus 030 (z. B. 050 claim_jobs): wieder in Reihenfolge einspielen
    for later in sorted(sql.parent.glob("*.sql")):
        if later.name >= "050":
            su.execute(later.read_text(encoding="utf-8"))
    cols = [r["c"] for r in su.execute("""SELECT unnest(proargnames) AS c FROM pg_proc WHERE proname = 'claim_jobs'
                                           AND pronamespace = 'ccm'::regnamespace""").fetchall()]
    assert cols[-7:] == ["job_id", "org_id", "message_id", "kind", "recipient_norm", "provider_key", "attempts"]
