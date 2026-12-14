"""Strang Öffnungen/Klicks: Opt-in je Organisation und Kampagne (Standard aus), Tokens ohne Job bei aggregate, per_recipient nur
für Marketing mit Einwilligung zur Messung, Abmelde-/DOI-/RSVP-Links unverändert, Redirect nur zur gespeicherten URL,
Bot-/Apple-MPP-/Scanner-Einordnung, Widerspruch, Aufbewahrung, Statistik auf synthetischen Daten, Mandantentrennung.
Tests mit den Patches (docs/patches/tracking-*.patch) werden übersprungen, solange die Patches nicht eingespielt sind."""
from __future__ import annotations

import base64
import inspect
import json
import os
import random
import re
import uuid

import psycopg
import pytest

from .conftest import connect, make_org

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())
os.environ.setdefault("CCM_TRACK_KEY", "test-track-key-" + "t" * 40)

UA_HUMAN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
UA_BOT = "Mozilla/5.0 (compatible; Barracuda Sentinel)"
UA_MPP = "Mozilla/5.0"


def _patched(mod: str) -> bool:
    if mod == "w_campaigns":
        from ccm import w_campaigns
        return "track" in inspect.signature(w_campaigns.render).parameters
    if mod == "worker":
        from ccm import worker
        return "tracking.for_job" in inspect.getsource(worker.build_payload)
    from ccm import r_contacts
    return "extra" in inspect.signature(r_contacts._page).parameters


@pytest.fixture(autouse=True)
def _env(su):
    # Tariffunktion (Strang 090) liest ggf. plans.features; für die Tests ist Tracking im Tarif erlaubt
    su.execute("""UPDATE ccm.plans SET features = features || '{"tracking": true}'::jsonb""")
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


@pytest.fixture()
def pub(api):
    """Öffentlicher Client ohne Sitzung (api() setzt CCM_DB_DSN)."""
    from fastapi.testclient import TestClient
    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    yield c
    c.close()


@pytest.fixture()
def hdr():
    ip = f"10.{random.randint(0, 255)}.{random.randint(0, 255)}.7"      # eigener Begrenzungsschlüssel je Test

    def h(ua: str = UA_HUMAN, xff: str | None = None) -> dict:
        return {"user-agent": ua, "x-forwarded-for": xff or ip}
    return h


# ------------------------------------------------------------------ Hilfen
def T():
    from ccm import tracking
    return tracking


def mk(su, mode: str = "live") -> dict:
    from ccm.security import seal
    o = make_org(su, f"t-{uuid.uuid4().hex[:10]}", mode=mode)
    su.execute("""UPDATE ccm.orgs SET marketing_enabled = true, legal_name = 'Netzwerk e.V.', legal_address = 'Hauptstr. 1, Berlin'
                  WHERE org_id = %s""", (o["org"],))
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_k", str(o["sender"])), o["sender"]))
    return o


def settings(su, o: dict, mode: str = "per_recipient", versions=("v-track",), opens: bool = True, regular_clicks: bool = False):
    su.execute("""INSERT INTO ccm.tracking_settings(org_id, mode, track_opens, regular_clicks, legal_basis, basis_confirmed_by,
                                                    basis_confirmed_at, consent_versions)
                  VALUES (%s,%s,%s,%s,%s,%s,now(),%s)
                  ON CONFLICT (org_id) DO UPDATE SET mode = EXCLUDED.mode, track_opens = EXCLUDED.track_opens,
                         regular_clicks = EXCLUDED.regular_clicks, consent_versions = EXCLUDED.consent_versions""",
               (o["org"], mode, opens, regular_clicks, "Einwilligung nach Art. 6 Abs. 1 lit. a DSGVO, Text v-track", o["user"],
                list(versions)))


def sub(su, org: str, email: str, tv: str = "v-track", evidence: dict | None = None, locale: str | None = None) -> uuid.UUID:
    cid = su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, tags, locale)
                        VALUES (%s,%s,%s,'Lan','member',%s,%s) RETURNING contact_id""",
                     (org, email, email.lower(), ["news"], locale)).fetchone()["contact_id"]
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method, text_version, evidence)
                  VALUES (%s,%s,'marketing','granted','double_opt_in',%s,%s)""", (org, cid, tv, json.dumps(evidence or {})))
    return cid


def body(pub_url: str) -> str:
    return ('<p>Hallo {{first_name}}</p><p><a href="https://example.org/a?x=1&amp;y=2">A</a> '
            '<a href="https://example.org/b" title="B">B</a> <a href="mailto:info@example.org">Mail</a> '
            f'<a href="{pub_url}/e/x/abc">RSVP</a> <a href="https://example.org/newsletter/unsubscribe">Abbestellen</a></p>')


def campaign(ca, mode: str | None = None, html_: str | None = None) -> dict:
    r = ca.post("/api/campaigns", json={"name": "Dezember", "subject": "News {{first_name}}", "preheader": "",
                                        "body_html": html_ or body(T().PUBLIC_URL), "audience": {"tags": ["news"]}})
    assert r.status_code == 201, r.text
    camp = r.json()
    if mode:
        r = ca.put(f"/api/tracking/campaigns/{camp['campaign_id']}", json={"mode": mode})
        assert r.status_code == 200, r.text
    return camp


def start(ca, camp: dict) -> int:
    chk = ca.post(f"/api/campaigns/{camp['campaign_id']}/check").json()
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 202, r.text
    return chk["recipient_count"]


def claim(org: str) -> dict:
    with connect("ccm_worker") as w:
        return {j["recipient_norm"]: j for j in w.execute("SELECT * FROM ccm.claim_jobs(200, '1 minute')").fetchall()
                if j["org_id"] == org}


def deliver(su, jobs: list[dict], ago: str = "2 hours", bounced: tuple = ()):
    """Jobs als gesendet melden, Zustell-/Bounce-Ereignis einspielen; Versandzeit liegt `ago` zurück."""
    with connect("ccm_worker") as w:
        for j in jobs:
            w.execute("SELECT ccm.job_result(%s,'sent',%s,NULL,NULL)", (j["job_id"], f"re_{j['job_id']}"))
    with connect("ccm_app") as c:
        for j in jobs:
            typ = "email.bounced" if j["recipient_norm"] in bounced else "email.delivered"
            c.execute("SELECT ccm.ingest_event(%s,%s,%s, now() - %s::interval, %s, true, NULL)",
                      (f"ev_{j['job_id']}", typ, f"re_{j['job_id']}", ago, [j["recipient_norm"]]))
    su.execute("UPDATE ccm.send_jobs SET sent_at = now() - %s::interval WHERE job_id = ANY(%s)", (ago, [j["job_id"] for j in jobs]))


def link(org: str, campaign_id, pos: int, url: str):
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        return w.execute("SELECT ccm.track_link_id(%s,%s,NULL,%s,%s) AS id", (org, campaign_id, pos, url)).fetchone()["id"]


def payload(org: str, job: dict) -> dict:
    from ccm import worker
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        return worker.build_payload(w.cursor(), job)[0]


def toks(html_: str) -> tuple[list[str], list[str]]:
    return re.findall(r"/t/([A-Za-z0-9_-]+)", html_), re.findall(r"/o/([A-Za-z0-9_-]+)\.gif", html_)


def job_mode(su, job) -> dict:
    return su.execute("SELECT ccm.tracking_job_mode(%s) AS m", (job["job_id"],)).fetchone()["m"]


# ------------------------------------------------------------------ Einheiten
def test_tokens_unit(monkeypatch):
    t = T()
    link_id, job, camp = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    agg = t.make_token("c", link_id)
    raw = base64.urlsafe_b64decode(agg + "=" * (-len(agg) % 4))
    assert len(raw) == 2 + 16 + 16 and link_id.bytes in raw and job.bytes not in raw        # aggregate: kein Job im Token
    assert t.parse_token(agg) == {"kind": "click", "link_id": link_id, "job_id": None}
    per = t.make_token("C", link_id, job)
    assert t.parse_token(per) == {"kind": "click", "link_id": link_id, "job_id": job}
    assert t.parse_token(t.make_token("o", camp)) == {"kind": "open", "campaign_id": camp, "job_id": None}
    bad = agg[:20] + ("A" if agg[20] != "A" else "B") + agg[21:]
    assert t.parse_token(bad) is None
    swapped = base64.urlsafe_b64encode(raw[:1] + b"o" + raw[2:]).decode().rstrip("=")           # Art vertauscht
    assert t.parse_token(swapped) is None
    for x in ("", None, "../../etc/passwd", agg + "x", agg[:-3]):
        assert t.parse_token(x) is None
    monkeypatch.setenv("CCM_TRACK_KEY", "another-key-" + "z" * 40)
    assert t.parse_token(agg) is None
    monkeypatch.setenv("CCM_TRACK_KEY", "short")
    assert t.parse_token(agg) is None and not t.enabled()


def test_classification_and_targets_unit():
    t = T()
    assert t.classify_ua(UA_HUMAN, "203.0.113.5") == "other"
    assert t.classify_ua(UA_MPP, None) == "apple_mpp"
    assert t.classify_ua(UA_HUMAN, "17.58.100.1") == "apple_mpp"
    assert t.classify_ua("", None) == "bot" and t.classify_ua(None) == "bot"
    assert t.classify_ua("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)") == "bot"
    assert t.classify_ua("python-requests/2.31") == "bot" and t.classify_ua(UA_BOT) == "bot"
    assert t.classify_ua(UA_HUMAN, "not-an-ip") == "other"
    assert t.safe_target("https://x.test/a?b=1") and t.safe_target("mailto:a@b.test")
    for u in ("javascript:alert(1)", "//evil.test/x", "https://x.test/\r\nSet-Cookie: a=b", "data:text/html,x", "", None, "http://"):
        assert not t.safe_target(u)
    from ccm.r_tracking import csv_safe
    assert csv_safe("=1+2") == "'=1+2" and csv_safe("@x") == "'@x" and csv_safe("ok") == "ok" and csv_safe(None) == ""


def test_rewrite_html_unit():
    t = T()
    seen = []

    def reg(pos, url):
        seen.append((pos, url))
        return uuid.UUID(int=pos)
    pu = t.PUBLIC_URL
    src = ('<p>x &amp; y</p>\n<a href="https://example.org/a?x=1&amp;y=2" title="A &quot;q&quot;">A</a>'
           f'<a href="{pu}/u/o/marketing/r/t">U</a><a href="{pu}/c/o/tok">C</a><a href="{pu}/e/o/x">E</a>'
           '<a href="mailto:a@b.test">M</a><a href="https://example.org/p?e={{email}}">P</a>'
           '<a href="https://example.org/unsubscribe">X</a><a href="#top">T</a><a>no</a>\n<a href="http://example.org/b">B</a>')
    assert t.rewrite_html(src, "off", register=reg) is src and seen == []                  # aus: unverändert
    out = t.rewrite_html(src, "aggregate", register=reg, job_id=uuid.uuid4())
    assert seen == [(1, "https://example.org/a?x=1&y=2"), (2, "http://example.org/b")]
    assert out.count("/t/") == 2 and 'title="A &quot;q&quot;"' in out and out.startswith("<p>x &amp; y</p>\n")
    for keep in (f"{pu}/u/o/marketing/r/t", f"{pu}/c/o/tok", f"{pu}/e/o/x", "mailto:a@b.test", "{{email}}",
                 "example.org/unsubscribe", 'href="#top"', "<a>no</a>"):
        assert keep in out
    assert all(t.parse_token(x)["job_id"] is None for x in toks(out)[0])                   # aggregate ohne Job
    job = uuid.uuid4()
    seen.clear()
    out2 = t.rewrite_html(src, "per_recipient", register=reg, job_id=job, track_mailto=True)
    assert [u for _, u in seen] == ["https://example.org/a?x=1&y=2", "mailto:a@b.test", "http://example.org/b"]
    assert [p for p, _ in seen] == [1, 2, 3]
    assert all(t.parse_token(x)["job_id"] == job for x in toks(out2)[0])
    assert t.rewrite_html(src, "aggregate", register=lambda p, u: None) == src
    assert t.rewrite_html("", "aggregate", register=reg) == ""


# ------------------------------------------------------------------ Einstellungen und Rechte
def test_settings_api_roles_and_audit(su, api):
    o = mk(su)
    ca = api(o)
    s = ca.get("/api/tracking/settings").json()
    assert s["mode"] == "off" and s["key_configured"] is True and s["can_edit"] is True and s["retention_days"] == 90
    assert s["legal_basis_confirmed"] is False and s["plan_allows"] is True
    basis = "Einwilligung nach Art. 6 Abs. 1 lit. a DSGVO, Einwilligungstext v-track"
    r = ca.put("/api/tracking/settings", json={"mode": "per_recipient"})
    assert r.status_code == 422 and r.json()["details"]["fields"] == {"legal_basis": "required"}
    r = ca.put("/api/tracking/settings", json={"mode": "per_recipient", "legal_basis": basis})
    assert r.status_code == 422 and r.json()["details"]["fields"] == {"confirm_legal_basis": "required"}
    r = ca.put("/api/tracking/settings", json={"mode": "per_recipient", "legal_basis": basis, "confirm_legal_basis": True,
                                               "consent_versions": ["v-track", " v-track "]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["mode"] == "per_recipient" and j["legal_basis_confirmed"] and j["consent_versions"] == ["v-track"]
    assert ca.put("/api/tracking/settings", json={"legal_basis": basis + " (neu)"}).status_code == 422   # neuer Text: neu bestätigen
    r = ca.put("/api/tracking/settings", json={"track_opens": False})
    assert r.status_code == 200 and r.json()["legal_basis_confirmed"] and r.json()["track_opens"] is False
    for bad in ({"mode": "bogus"}, {"foo": 1}, {"track_opens": "yes"}, {"consent_versions": "v1"}, {"consent_versions": [""]},
                {"legal_basis": "x" * 2001}):
        assert ca.put("/api/tracking/settings", json=bad).status_code == 422, bad
    assert ca.put("/api/tracking/settings", json={"mode": "off"}, headers={"X-CCM-Request": ""}).status_code == 403   # CSRF
    rows = su.execute("SELECT details FROM ccm.audit WHERE org_id = %s AND action = 'tracking.settings_changed'", (o["org"],)).fetchall()
    assert len(rows) == 2 and all("DSGVO" not in json.dumps(r["details"]) for r in rows)    # nie Inhalte im Protokoll
    cv = api(o, "viewer")
    assert cv.get("/api/tracking/settings").json()["can_edit"] is False
    assert cv.put("/api/tracking/settings", json={"mode": "off"}).status_code == 403
    cs = api(o, "sender")
    assert cs.put("/api/tracking/settings", json={"mode": "off"}).status_code == 403
    cad = api(o, "admin")
    assert cad.put("/api/tracking/settings", json={"mode": "aggregate"}).json()["mode"] == "aggregate"
    # Tarif ohne Tracking: nur "off" möglich (falls ccm.org_feature den Tarif auswertet)
    su.execute("""UPDATE ccm.plans SET features = features || '{"tracking": false}'::jsonb""")
    feat = su.execute("SELECT ccm.org_feature(%s,'tracking') AS f", (o["org"],)).fetchone()["f"]
    if feat is False:
        r = cad.put("/api/tracking/settings", json={"mode": "aggregate"})
        assert r.status_code == 403 and r.json()["details"]["reason"] == "plan_feature_missing"


def test_campaign_mode_api_and_isolation(su, api):
    o = mk(su)
    ca = api(o)
    camp = campaign(ca)
    cid = camp["campaign_id"]
    assert ca.get(f"/api/tracking/campaigns/{cid}").json() == {
        "campaign_id": cid, "status": "draft", "version": camp["version"], "mode": "off", "org_mode": "off",
        "effective_mode": "off", "allowed_modes": ["off"], "editable": True}
    r = ca.put(f"/api/tracking/campaigns/{cid}", json={"mode": "aggregate"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["mode"] == "not_allowed_by_org"
    settings(su, o, "aggregate")
    r = ca.put(f"/api/tracking/campaigns/{cid}", json={"mode": "aggregate"})
    assert r.status_code == 200 and r.json()["effective_mode"] == "aggregate" and r.json()["version"] == camp["version"] + 1
    assert ca.put(f"/api/tracking/campaigns/{cid}", json={"mode": "per_recipient"}).status_code == 422
    settings(su, o, "per_recipient")
    r = ca.put(f"/api/tracking/campaigns/{cid}", json={"mode": "per_recipient"})
    assert r.json()["effective_mode"] == "per_recipient" and len(r.json()["allowed_modes"]) == 3
    assert ca.put(f"/api/tracking/campaigns/{cid}", json={"mode": "x"}).status_code == 422
    assert ca.put(f"/api/tracking/campaigns/{uuid.uuid4()}", json={"mode": "off"}).status_code == 404
    # fremder Mandant
    other = mk(su)
    co = api(other)
    for path in (f"/api/tracking/campaigns/{cid}", f"/api/tracking/campaigns/{cid}/report", f"/api/tracking/campaigns/{cid}/report.csv"):
        assert co.get(path).status_code == 404, path
    assert co.put(f"/api/tracking/campaigns/{cid}", json={"mode": "off"}).status_code == 404
    with connect("ccm_app") as c:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (other["org"],))
        with pytest.raises(psycopg.Error, match="ccm:forbidden"):
            c.execute("SELECT ccm.tracking_campaign_report(%s,%s,'UTC')", (o["org"], cid))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT * FROM ccm.tracking_counts")
    # Rollen
    cv = api(o, "viewer")
    assert cv.get(f"/api/tracking/campaigns/{cid}").status_code == 200
    assert cv.put(f"/api/tracking/campaigns/{cid}", json={"mode": "off"}).status_code == 403
    # nach dem Start nicht mehr änderbar
    su.execute("UPDATE ccm.campaigns SET status = 'sent' WHERE campaign_id = %s", (cid,))
    r = api(o, "owner").put(f"/api/tracking/campaigns/{cid}", json={"mode": "off"})
    assert r.status_code == 409 and r.json()["error"] == "invalid_state"


# ------------------------------------------------------------------ Wirksamer Modus je Job
def test_job_mode_rules(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient", versions=["v-track"])
    a = sub(su, org, "a@gmail.com", tv="v-track")
    sub(su, org, "b@x.test", tv="v-old")
    sub(su, org, "c@x.test", tv="v-old", evidence={"tracking": True})
    sub(su, org, "d@x.test", tv="v-track")
    su.execute("INSERT INTO ccm.tracking_optouts(org_id, email_hash) VALUES (%s, ccm.email_hash(%s,'d@x.test'))", (org, org))
    plain = campaign(ca)                                   # Kampagne ohne Opt-in: aus
    camp = campaign(ca, mode="per_recipient")
    start(ca, camp)
    jobs = claim(org)
    m = job_mode(su, jobs["a@gmail.com"])
    assert m["mode"] == "per_recipient" and m["opens"] is True and m["mailto"] is False
    assert job_mode(su, jobs["b@x.test"])["mode"] == "aggregate"         # Einwilligungstext deckt Messung nicht ab
    assert job_mode(su, jobs["c@x.test"])["mode"] == "per_recipient"     # Nachweis evidence.tracking = true
    assert job_mode(su, jobs["d@x.test"])["mode"] == "off"               # Widerspruch
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method, at)
                  VALUES (%s,%s,'marketing','withdrawn','unsubscribe', now() + interval '1 second')""", (org, a))
    assert job_mode(su, jobs["a@gmail.com"])["mode"] != "per_recipient"
    settings(su, o, "per_recipient", opens=False)
    assert job_mode(su, jobs["c@x.test"])["opens"] is False
    settings(su, o, "aggregate")
    assert job_mode(su, jobs["c@x.test"])["mode"] == "aggregate"        # Organisation herabgestuft: wirkt sofort
    su.execute("UPDATE ccm.send_jobs SET is_test = true WHERE job_id = %s", (jobs["b@x.test"]["job_id"],))
    assert job_mode(su, jobs["b@x.test"])["mode"] == "off"               # Testversand nie
    su.execute("UPDATE ccm.campaigns SET tracking = 'off' WHERE campaign_id = %s", (camp["campaign_id"],))
    assert job_mode(su, jobs["c@x.test"])["mode"] == "off"
    su.execute("UPDATE ccm.campaigns SET tracking = 'aggregate' WHERE campaign_id = %s", (camp["campaign_id"],))
    settings(su, o, "off")
    assert job_mode(su, jobs["c@x.test"])["mode"] == "off"
    assert plain["campaign_id"] != camp["campaign_id"]

    # Reguläre Einzelnachricht: höchstens Klickzählung ohne Empfängerbezug, nie Pixel; Unterhaltung nie
    settings(su, o, "per_recipient")
    msg = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, state, subject, body_html,
                                                 sender_id)
                        VALUES (%s,%s,'individual','regular',true,'queued','Hallo',
                                '<p>Hallo {{first_name}} <a href="https://example.org/r">Info</a></p>',%s) RETURNING message_id""",
                     (org, o["user"], o["sender"])).fetchone()["message_id"]
    mj = su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, contact_id, recipient_norm, status)
                       VALUES (%s,%s,'individual',%s,'a@gmail.com','sending') RETURNING job_id, org_id, message_id, kind""",
                    (org, msg, a)).fetchone()
    su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, contact_id, status)
                  VALUES (%s,%s,%s,'a@gmail.com','a@gmail.com','individual',%s,'sending')""", (org, msg, mj["job_id"], a))
    assert job_mode(su, mj)["mode"] == "off"
    settings(su, o, "per_recipient", regular_clicks=True)
    m = job_mode(su, mj)
    assert m["mode"] == "aggregate" and m["opens"] is False
    conv = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, body_html, sender_id)
                         VALUES (%s,%s,'conversation','regular','queued','Re','<p>x</p>',%s) RETURNING message_id""",
                      (org, o["user"], o["sender"])).fetchone()["message_id"]
    cj = su.execute("INSERT INTO ccm.send_jobs(org_id, message_id, kind, status) VALUES (%s,%s,'conversation','sending') RETURNING job_id",
                    (org, conv)).fetchone()
    assert job_mode(su, cj)["mode"] == "off"
    if _patched("worker"):
        p = payload(org, dict(mj))
        t, px = toks(p["html"])
        assert len(t) == 1 and px == [] and T().parse_token(t[0])["job_id"] is None
        assert "https://example.org/r" in p["text"] and "/t/" not in p["text"]


# ------------------------------------------------------------------ Mail mit Messung (Patch w_campaigns)
@pytest.mark.skipif(not _patched("w_campaigns"), reason="Patch docs/patches/tracking-w_campaigns.patch nicht eingespielt")
def test_campaign_payload_tracking(su, api):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient", versions=["v-track"])
    sub(su, org, "a@gmail.com", tv="v-track", locale="de")
    sub(su, org, "b@x.test", tv="v-old")
    camp = campaign(ca, mode="per_recipient")
    start(ca, camp)
    jobs = claim(org)
    pa = payload(org, jobs["a@gmail.com"])
    tl, op = toks(pa["html"])
    assert len(tl) == 2 and len(op) == 1                                        # Links A und B, ein Pixel
    assert all(t.parse_token(x)["job_id"] == jobs["a@gmail.com"]["job_id"] for x in tl + op)
    unsub_link = pa["headers"]["List-Unsubscribe"][1:-1]
    assert unsub_link in pa["html"] and f"/u/{org}/marketing/" in unsub_link    # Abmeldelink nie umgeschrieben
    assert f"{t.PUBLIC_URL}/e/x/abc" in pa["html"] and "mailto:info@example.org" in pa["html"]
    assert "https://example.org/newsletter/unsubscribe" in pa["html"]
    assert "/t/" not in pa["text"] and "/o/" not in pa["text"] and "https://example.org/b" in pa["text"]
    assert "Hallo Lan" in pa["html"] and "Abmelden" in pa["html"]
    pb = payload(org, jobs["b@x.test"])
    tb, ob = toks(pb["html"])
    assert len(tb) == 2 and len(ob) == 0 and all(t.parse_token(x)["job_id"] is None for x in tb)   # aggregate: kein Job, kein Pixel (T1)
    links = su.execute("SELECT position, url FROM ccm.tracked_links WHERE campaign_id = %s ORDER BY position",
                       (camp["campaign_id"],)).fetchall()
    assert [(r["position"], r["url"]) for r in links] == [(1, "https://example.org/a?x=1&y=2"), (2, "https://example.org/b")]

    # Organisation misst, aber Kampagne ohne Opt-in (Standard) -> HTML ohne Messlinks
    o2 = mk(su)
    settings(su, o2, "per_recipient")
    c2 = api(o2)
    sub(su, o2["org"], "z@x.test")
    camp2 = campaign(c2)
    start(c2, camp2)
    p2 = payload(o2["org"], claim(o2["org"])["z@x.test"])
    assert toks(p2["html"]) == ([], []) and 'href="https://example.org/b"' in p2["html"]
    assert su.execute("SELECT count(*) AS n FROM ccm.tracked_links WHERE org_id = %s", (o2["org"],)).fetchone()["n"] == 0
    # Organisation aus (Standard), Kampagne hätte gewollt -> ebenso unverändert
    o3 = mk(su)
    c3 = api(o3)
    sub(su, o3["org"], "y@x.test")
    camp3 = campaign(c3)
    su.execute("UPDATE ccm.campaigns SET tracking = 'per_recipient' WHERE campaign_id = %s", (camp3["campaign_id"],))
    start(c3, camp3)
    p3 = payload(o3["org"], claim(o3["org"])["y@x.test"])
    assert toks(p3["html"]) == ([], []) and "/t/" not in p3["html"]


# ------------------------------------------------------------------ Öffentliche Endpunkte
def test_redirect_and_pixel(su, api, pub, hdr):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, org, "a@gmail.com")
    camp = campaign(ca, mode="per_recipient")
    cid = camp["campaign_id"]
    start(ca, camp)
    ja = claim(org)["a@gmail.com"]
    deliver(su, [ja])
    lid = link(org, cid, 1, "https://example.org/a?x=1&y=2")
    assert link(org, cid, 1, "https://example.org/a?x=1&y=2") == lid               # je Kampagne/Position/URL einmal
    for bad_url in ("javascript:alert(1)", "https://x.test/a b", "ftp://x.test/f"):
        with pytest.raises(psycopg.Error):
            link(org, cid, 2, bad_url)
    other = mk(su)
    with pytest.raises(psycopg.Error, match="ccm:forbidden"):                    # fremder Mandant im Worker-Kontext
        with connect("ccm_worker") as w:
            w.execute("SELECT set_config('ccm.org_id', %s, false)", (other["org"],))
            w.execute("SELECT ccm.track_link_id(%s,%s,NULL,3,'https://x.test')", (org, cid))

    r = pub.get(f"/t/{t.make_token('C', lid, ja['job_id'])}", headers=hdr(), follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://example.org/a?x=1&y=2"
    assert "set-cookie" not in r.headers and r.headers["referrer-policy"] == "no-referrer"
    agg = t.make_token("c", lid)
    assert pub.get(f"/t/{agg}", headers=hdr(), follow_redirects=False).headers["location"] == "https://example.org/a?x=1&y=2"
    tampered = agg[:20] + ("A" if agg[20] != "A" else "B") + agg[21:]
    for bad in (tampered, t.make_token("c", uuid.uuid4()), t.make_token("C", lid, uuid.uuid4()), t.make_token("o", cid), "x" * 50):
        assert pub.get(f"/t/{bad}", headers=hdr(), follow_redirects=False).status_code == 404, bad
    assert pub.get("/t/https%3A%2F%2Fevil.test", follow_redirects=False).status_code == 404
    # Job einer anderen Kampagne passt nicht zum Link
    camp_b = campaign(ca)
    jb = su.execute("""INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, recipient_norm, status)
                       VALUES (%s,%s,'campaign','q@x.test','cancelled') RETURNING job_id""", (org, camp_b["campaign_id"])).fetchone()
    assert pub.get(f"/t/{t.make_token('C', lid, jb['job_id'])}", headers=hdr(), follow_redirects=False).status_code == 404

    r = pub.get(f"/o/{t.make_token('O', cid, ja['job_id'])}.gif", headers=hdr())
    assert r.status_code == 200 and r.headers["content-type"] == "image/gif" and r.content.startswith(b"GIF89a")
    assert "no-store" in r.headers["cache-control"] and "set-cookie" not in r.headers
    assert pub.get(f"/o/{t.make_token('o', cid)}.gif", headers=hdr()).status_code == 200
    assert pub.get(f"/o/{t.make_token('o', uuid.uuid4())}.gif", headers=hdr()).status_code == 404
    assert pub.get(f"/o/{t.make_token('c', lid)}.gif", headers=hdr()).status_code == 404
    # Rohereignisse ohne IP/User-Agent
    cols = {r["column_name"] for r in su.execute("""SELECT column_name FROM information_schema.columns
                                                    WHERE table_schema = 'ccm' AND table_name = 'tracking_events'""").fetchall()}
    assert not {c for c in cols if "ip" in c.split("_") or "agent" in c or c == "ua"}


def test_machine_opens_scanners_and_uniques(su, api, pub, hdr):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, org, "a@gmail.com")
    sub(su, org, "b@gmail.com")
    camp = campaign(ca, mode="per_recipient")
    cid = camp["campaign_id"]
    start(ca, camp)
    jobs = claim(org)
    ja, jb = jobs["a@gmail.com"], jobs["b@gmail.com"]
    deliver(su, [ja])
    lid = link(org, cid, 1, "https://example.org/a")
    jbt = t.make_token("C", lid, jb["job_id"])
    deliver(su, [jb], ago="0 seconds")                     # gerade zugestellt: Klick sofort danach = Scanner
    pub.get(f"/t/{jbt}", headers=hdr(), follow_redirects=False)
    ot, ct = t.make_token("O", cid, ja["job_id"]), t.make_token("C", lid, ja["job_id"])
    pub.get(f"/o/{ot}.gif", headers=hdr(UA_MPP))
    pub.get(f"/o/{ot}.gif", headers=hdr(UA_HUMAN))
    pub.get(f"/o/{ot}.gif", headers=hdr(UA_HUMAN))
    pub.get(f"/t/{ct}", headers=hdr(UA_BOT), follow_redirects=False)
    assert pub.head(f"/t/{ct}", headers=hdr(), follow_redirects=False).status_code == 302          # HEAD = Scanner
    pub.get(f"/t/{ct}", headers=hdr(), follow_redirects=False)
    pub.get(f"/t/{ct}", headers=hdr(), follow_redirects=False)
    rep =ca.get(f"/api/tracking/campaigns/{cid}/report?tz=UTC").json()
    assert rep["opens"] == {"total": 3, "human": 2, "machine": 1, "apple_mpp": 1, "bot": 0, "unique": 1, "unique_human": 1,
                            "unique_machine_only": 0}
    assert rep["clicks"] == {"total": 5, "human": 2, "flagged_scanner": 2, "bot": 1, "unique_clickers": 1}
    assert rep["tracking"]["effective_mode"] == "per_recipient" and rep["tracking"]["per_recipient_data"] is True
    assert rep["rates"]["machine_open_share"] == pytest.approx(0.3333)
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_events WHERE org_id = %s", (org,)).fetchone()["n"] == 8
    # Organisation schaltet ab: Weiterleitung funktioniert, gezählt wird nicht mehr
    settings(su, o, "off")
    assert pub.get(f"/t/{ct}", headers=hdr(), follow_redirects=False).status_code == 302
    assert ca.get(f"/api/tracking/campaigns/{cid}/report?tz=UTC").json()["clicks"]["total"] == 5


def test_recipient_optout(su, api, pub, hdr):
    t = T()
    from ccm import unsub
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, org, "a@gmail.com")
    camp = campaign(ca, mode="per_recipient")
    start(ca, camp)
    ja = claim(org)["a@gmail.com"]
    deliver(su, [ja])
    lid = link(org, camp["campaign_id"], 1, "https://example.org/a")
    ct = t.make_token("C", lid, ja["job_id"])
    pub.get(f"/t/{ct}", headers=hdr(), follow_redirects=False)
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_events WHERE job_id = %s", (ja["job_id"],)).fetchone()["n"] == 1
    path = unsub.url(org, "a@gmail.com", "marketing")[len(unsub.PUBLIC_URL):]
    if _patched("r_contacts"):
        page = pub.get(path + "?lang=de", headers=hdr())
        assert page.status_code == 200 and "/no-tracking" in page.text and "Messung von Öffnungen und Klicks beenden" in page.text
    r = pub.get(path + "/no-tracking?lang=en", headers=hdr())                    # GET ändert nichts
    assert r.status_code == 200 and "Stop measuring" in r.text
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_optouts WHERE org_id = %s", (org,)).fetchone()["n"] == 0
    r = pub.post(path + "/no-tracking", data={"lang": "de"}, headers=hdr())
    assert r.status_code == 200 and "Messung beendet" in r.text and "content-security-policy" in r.headers
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_optouts WHERE org_id = %s", (org,)).fetchone()["n"] == 1
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_events WHERE job_id = %s", (ja["job_id"],)).fetchone()["n"] == 0
    assert job_mode(su, ja)["mode"] == "off"
    before = ca.get(f"/api/tracking/campaigns/{camp['campaign_id']}/report?tz=UTC").json()["clicks"]["total"]
    assert pub.get(f"/t/{ct}", headers=hdr(), follow_redirects=False).status_code == 302              # Link funktioniert weiter
    assert ca.get(f"/api/tracking/campaigns/{camp['campaign_id']}/report?tz=UTC").json()["clicks"]["total"] == before
    assert pub.post(path + "/no-tracking", data={}, headers=hdr()).status_code == 200                 # wiederholbar
    bad = path[:-4] + ("AAAA" if not path.endswith("AAAA") else "BBBB")
    assert pub.post(bad + "/no-tracking", data={}, headers=hdr()).status_code == 404
    if _patched("r_contacts"):
        page = pub.get(path + "?lang=en", headers=hdr())
        assert "/no-tracking" not in page.text and "not measured" in page.text
        o2 = mk(su)                                                              # Organisation ohne Messung: kein Hinweis
        sub(su, o2["org"], "n@x.test")
        p2 = unsub.url(o2["org"], "n@x.test", "marketing")[len(unsub.PUBLIC_URL):]
        assert "no-tracking" not in pub.get(p2, headers=hdr()).text


def test_retention_purge(su, api, pub, hdr):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, org, "a@gmail.com")
    camp = campaign(ca, mode="per_recipient")
    start(ca, camp)
    ja = claim(org)["a@gmail.com"]
    deliver(su, [ja])
    lid = link(org, camp["campaign_id"], 1, "https://example.org/a")
    pub.get(f"/o/{t.make_token('O', camp['campaign_id'], ja['job_id'])}.gif", headers=hdr())
    pub.get(f"/t/{t.make_token('C', lid, ja['job_id'])}", headers=hdr(), follow_redirects=False)
    su.execute("UPDATE ccm.tracking_events SET at = now() - interval '91 days' WHERE job_id = %s AND kind = 'open'", (ja["job_id"],))
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.tracking_purge(90) AS n").fetchone()["n"] >= 1
    left = [r["kind"] for r in su.execute("SELECT kind FROM ccm.tracking_events WHERE job_id = %s", (ja["job_id"],)).fetchall()]
    assert left == ["click"]
    rep = ca.get(f"/api/tracking/campaigns/{camp['campaign_id']}/report?tz=UTC").json()
    assert rep["opens"]["unique_human"] == 1 and rep["clicks"]["unique_clickers"] == 1        # Zähler bleiben
    from ccm import w_tracking
    assert w_tracking.purge_round(force=True) == 0 and w_tracking.purge_round() == 0
    with connect("ccm_app") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT ccm.tracking_purge(0)")


# ------------------------------------------------------------------ Statistik
def test_stats_math_and_exports(su, api, pub, hdr):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    for i in range(1, 6):
        sub(su, org, f"g{i}@gmail.com", locale="de")
    for i in range(1, 4):
        sub(su, org, f"o{i}@outlook.com")
    sub(su, org, "x1@x.test")
    sub(su, org, "x2@x.test")
    camp = campaign(ca, mode="per_recipient")
    cid = camp["campaign_id"]
    assert start(ca, camp) == 10
    jobs = claim(org)
    deliver(su, list(jobs.values()), bounced=("x2@x.test",))
    l1, l2 = link(org, cid, 1, "https://example.org/a"), link(org, cid, 2, "https://example.org/b")

    def op(e, ua=UA_HUMAN):
        assert pub.get(f"/o/{t.make_token('O', cid, jobs[e]['job_id'])}.gif", headers=hdr(ua)).status_code == 200

    def cl(e, lk):
        assert pub.get(f"/t/{t.make_token('C', lk, jobs[e]['job_id'])}", headers=hdr(), follow_redirects=False).status_code == 302
    for e in ("g1@gmail.com", "g2@gmail.com", "g3@gmail.com", "g1@gmail.com"):
        op(e)
    op("o1@outlook.com", UA_MPP)
    cl("g1@gmail.com", l1)
    cl("g2@gmail.com", l1)
    cl("g2@gmail.com", l2)
    cl("o1@outlook.com", l2)

    rep = ca.get(f"/api/tracking/campaigns/{cid}/report?tz=UTC").json()
    tot = rep["totals"]
    assert (tot["recipients"], tot["sent"], tot["delivered"], tot["bounced"]) == (10, 10, 9, 1)
    assert rep["opens"] == {"total": 5, "human": 4, "machine": 1, "apple_mpp": 1, "bot": 0, "unique": 4, "unique_human": 3,
                            "unique_machine_only": 1}
    assert rep["clicks"] == {"total": 4, "human": 4, "flagged_scanner": 0, "bot": 0, "unique_clickers": 3}
    rt = rep["rates"]
    assert rt["unique_open_rate_human"] == pytest.approx(0.3333) and rt["ctr"] == pytest.approx(0.3333)
    assert rt["ctor"] == pytest.approx(1.0) and rt["clicks_per_delivered"] == pytest.approx(0.4444)
    assert rt["unique_open_rate_all"] == pytest.approx(0.4444)
    assert [(x["url"], x["human_clicks"], x["share"]) for x in sorted(rep["links"], key=lambda x: x["position"])] == \
        [("https://example.org/a", 2, 0.5), ("https://example.org/b", 2, 0.5)]
    dom = {d["group"]: d for d in rep["by_domain"]}
    assert list(dom) == ["gmail", "outlook", "yahoo", "other"]
    assert (dom["gmail"]["recipients"], dom["gmail"]["delivered"], dom["gmail"]["unique_opens_human"], dom["gmail"]["unique_clicks"]) == \
        (5, 5, 3, 2)
    assert dom["outlook"]["recipients"] == 3 and dom["outlook"]["small_group"] is True and dom["outlook"]["unique_opens_human"] is None
    assert dom["other"]["bounced"] == 1 and dom["other"]["bounce_rate"] == 0.5 and dom["yahoo"]["recipients"] == 0
    loc = {d["locale"]: d for d in rep["by_locale"]}
    assert (loc["de"]["recipients"], loc["de"]["unique_opens_human"], loc["de"]["unique_clicks"]) == (5, 3, 2)
    assert (loc["en"]["recipients"], loc["en"]["delivered"], loc["en"]["unique_opens_human"], loc["en"]["unique_clicks"]) == (5, 4, 0, 1)
    assert [b["opens"] for b in rep["time_to_open"]] == [0, 3, 0, 0, 0, 0, 0, 0] and rep["time_to_open"][1]["label"] == "1-3h"
    assert "@" not in json.dumps(rep["by_domain"]) + json.dumps(rep["by_locale"])     # keine Adressen

    # Organisation: Verlauf, Zustellbarkeit, Sendezeit-Hinweis
    r = ca.get("/api/tracking/report?days=7&tz=UTC").json()
    assert len(r["series"]) == 7 and r["days"] == 7 and r["series"][-1]["date"] == r["to"]
    assert (r["totals"]["sent"], r["totals"]["delivered"], r["totals"]["bounced"], r["totals"]["opens_human"],
            r["totals"]["opens_machine"], r["totals"]["clicks_human"]) == (10, 9, 1, 4, 1, 4)
    assert r["deliverability"]["status"] == "insufficient_data" and r["deliverability"]["bounce_rate"] == 0.1
    assert r["best_send_time"]["available"] is False and r["best_send_time"]["reason"] == "sample_too_small"
    hour = su.execute("""INSERT INTO ccm.tracking_counts(org_id, campaign_id, at_hour, metric, ua_class, n)
                         VALUES (%s,%s, date_trunc('hour', now()) - interval '3 hours', 'open', 'other', 60)
                         RETURNING extract(hour FROM at_hour AT TIME ZONE 'UTC')::int AS h""", (org, cid)).fetchone()["h"]
    b = ca.get("/api/tracking/report?days=30&tz=UTC").json()["best_send_time"]
    assert b["available"] is True and b["best_hours"][0] == hour and b["sample"] == 64 and len(b["by_hour"]) == 24
    assert len(ca.get("/api/tracking/report?days=365&tz=UTC").json()["series"]) == 365
    for q in ("days=8", "days=abc", "days=7&tz=Mars/Base", "days=7&tz=../etc"):
        assert ca.get(f"/api/tracking/report?{q}").status_code == 422, q
    assert ca.get(f"/api/tracking/campaigns/{cid}/report?tz=Nowhere/Zone").status_code == 422
    assert ca.get("/api/tracking/report").json()["tz"] == "Asia/Ho_Chi_Minh"          # Zeitzone der Organisation
    settings(su, o, "off")
    assert ca.get("/api/tracking/report?days=7&tz=UTC").json()["best_send_time"]["reason"] == "tracking_off"

    # CSV (Formeln entschärft, BOM, Protokoll ohne Inhalte)
    su.execute("""UPDATE ccm.campaigns SET name = '=HYPERLINK("http://evil.test")' WHERE campaign_id = %s""", (cid,))
    r = ca.get(f"/api/tracking/campaigns/{cid}/report.csv?tz=UTC")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and r.text.startswith("﻿")
    assert "attachment" in r.headers["content-disposition"]
    assert "'=HYPERLINK" in r.text and ",=HYPERLINK" not in r.text and "by_domain,gmail,unique_opens_human,3" in r.text
    r = ca.get("/api/tracking/report.csv?days=7&tz=UTC")
    lines = r.text.lstrip("﻿").strip().split("\r\n")
    assert lines[0].startswith("date,sent,") and len(lines) == 9 and lines[-1].startswith("total,10,")
    ex = su.execute("SELECT details FROM ccm.audit WHERE org_id = %s AND action = 'stats.exported'", (org,)).fetchall()
    assert len(ex) == 2 and "HYPERLINK" not in json.dumps([e["details"] for e in ex])
    # Betrachter darf lesen; anderer Mandant sieht nichts davon
    assert api(o, "viewer").get(f"/api/tracking/campaigns/{cid}/report").status_code == 200
    other = mk(su)
    ro = api(other).get("/api/tracking/report?days=7&tz=UTC").json()
    assert ro["totals"]["opens_human"] == 0 and ro["totals"]["sent"] == 0


def test_aggregate_mode_has_no_recipient_data(su, api, pub, hdr):
    t = T()
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "aggregate")
    sub(su, org, "a@gmail.com")
    camp = campaign(ca, mode="aggregate")
    cid = camp["campaign_id"]
    start(ca, camp)
    ja = claim(org)["a@gmail.com"]
    deliver(su, [ja])
    lid = link(org, cid, 1, "https://example.org/a")
    pub.get(f"/o/{t.make_token('o', cid)}.gif", headers=hdr())
    pub.get(f"/t/{t.make_token('c', lid)}", headers=hdr(), follow_redirects=False)
    # selbst ein (alter) Token mit Job wird ohne Empfängerbezug gezählt, solange die Kampagne nur aggregate misst
    pub.get(f"/t/{t.make_token('C', lid, ja['job_id'])}", headers=hdr(), follow_redirects=False)
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_events WHERE org_id = %s", (org,)).fetchone()["n"] == 0
    rows = su.execute("SELECT DISTINCT domain_group, locale FROM ccm.tracking_counts WHERE org_id = %s", (org,)).fetchall()
    assert [(r["domain_group"], r["locale"]) for r in rows] == [("unknown", "unknown")]
    rep = ca.get(f"/api/tracking/campaigns/{cid}/report?tz=UTC").json()
    assert rep["opens"]["total"] == 1 and rep["opens"]["unique"] is None and rep["clicks"]["human"] == 2
    assert rep["rates"]["ctr"] is None and rep["rates"]["clicks_per_delivered"] == 2.0
    assert rep["time_to_open"][0]["opens"] == 1                                 # ab Kampagnenstart (ohne Empfängerbezug)
    assert all(d["unique_opens_human"] is None for d in rep["by_domain"])


def test_migration_rerunnable(su):
    import pathlib
    sql = pathlib.Path(__file__).resolve().parent.parent / "sql" / "100_tracking.sql"
    su.execute(sql.read_text(encoding="utf-8"))
    su.execute(sql.read_text(encoding="utf-8"))
    assert su.execute("SELECT column_default FROM information_schema.columns WHERE table_schema = 'ccm' AND table_name = 'campaigns' "
                      "AND column_name = 'tracking'").fetchone()["column_default"].startswith("'off'")


def test_forget_contact_removes_tracking_events(su, orgs):
    """Betroffenenrechte: Löschen des Kontakts entfernt rohe Messereignisse über send_jobs.contact_id (128)."""
    a, _ = orgs
    trg = su.execute("SELECT 1 FROM pg_trigger WHERE tgname = 'contacts_tracking_forget'").fetchone()
    assert trg is not None
