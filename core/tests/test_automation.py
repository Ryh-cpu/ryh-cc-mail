"""Strang Formulare/Automationen: öffentliches Anmeldeformular (Double-Opt-in über 020, Honeypot, Mindest-Ausfüllzeit, Herkunft,
CORS, Sperrliste), Automationen (Willkommen bei Gruppenzugang, Geburtstag einmal je Jahr, Marketing nur mit Einwilligung und
Freischaltung, verantwortlicher Benutzer, Versandmodus, Warten/Bedingung, Schnittstelle automation_enqueue), Mandantentrennung,
Rechte. Kein echter Versand: es werden nur Warteschlangeneinträge geprüft; wo der Worker sendet, ist Resend gemockt."""
from __future__ import annotations

import base64
import os
import re
import time
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, add_test_recipient, connect, make_org

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())

TZ = "Asia/Ho_Chi_Minh"


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Nach jedem Test alle Mandanten sperren: offene Jobs dieser Tests werden von späteren claim_jobs-Aufrufen nie vergeben."""
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


# ------------------------------------------------------------------ Hilfen
def mk(su, mode: str = "live", marketing: bool = False, legal: bool = True) -> dict:
    o = make_org(su, f"t-{uuid.uuid4().hex[:10]}", mode=mode)
    su.execute("UPDATE ccm.orgs SET marketing_enabled = %s, legal_name = %s, legal_address = %s WHERE org_id = %s",
               (marketing, "Netzwerk e.V." if legal else None, "Hauptstr. 1, 10115 Berlin" if legal else None, o["org"]))
    return o


def person(su, org: str, email: str, relationship: str | None = "member", locale: str | None = None, first: str = "Lan"):
    return su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, locale)
                         VALUES (%s,%s,%s,%s,%s,%s) RETURNING contact_id""",
                      (org, email, email.lower(), first, relationship, locale)).fetchone()["contact_id"]


def consent(su, org: str, cid, status: str = "granted"):
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method, at, text_version)
                  VALUES (%s,%s,'marketing',%s,'double_opt_in',clock_timestamp(),'v1')""", (org, cid, status))


def group(su, org: str, name: str = "Mitglieder"):
    return su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,%s) RETURNING group_id", (org, name)).fetchone()["group_id"]


def suppress(su, org: str, email: str, reason: str = "complaint", scope: str = "all"):
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,%s), %s, %s)",
               (org, org, email.lower(), reason, scope))


def worker(sql: str, args=()):
    with connect("ccm_worker") as w:
        return w.execute(sql, args).fetchall()


def detect(aid) -> int:
    return worker("SELECT ccm.automation_detect(%s) AS n", (aid,))[0]["n"]


def advance(org: str) -> list[dict]:
    out = []
    for r in worker("SELECT run_id, org_id FROM ccm.automation_due_runs(1000)"):
        if r["org_id"] == org:
            out.append(worker("SELECT ccm.automation_advance(%s) AS r", (r["run_id"],))[0]["r"])
    return out


def runs(su, aid) -> list[dict]:
    return su.execute("""SELECT r.*, k.email_norm FROM ccm.automation_runs r JOIN ccm.contacts k USING (contact_id)
                          WHERE automation_id = %s ORDER BY k.email_norm, instance_key""", (aid,)).fetchall()


def auto_messages(su, aid) -> list[dict]:
    return su.execute("SELECT * FROM ccm.messages WHERE automation_id = %s ORDER BY created_at", (aid,)).fetchall()


SEND = {"type": "send_email", "subject": "Willkommen {{first_name}}", "body_html": "<p>Hallo {{first_name}}</p><script>x</script>",
        "locale_variants": {"vi": {"subject": "Chào {{first_name}}", "body_html": "<p>Xin chào</p>"}}}


def create_auto(c, **kw) -> dict:
    body = {"name": "Willkommen", "trigger_type": "manual", "trigger_config": {}, "classification": "regular", "steps": [SEND]}
    body.update(kw)
    r = c.post("/api/automations", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def activate(c, a: dict):
    r = c.post(f"/api/automations/{a['automation_id']}/activate")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "active"
    return r.json()


def public_client(ip: str | None = None):
    from fastapi.testclient import TestClient

    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-Forwarded-For"] = ip or f"198.51.100.{uuid.uuid4().int % 250 + 1}"
    return c


@contextmanager
def as_worker_pool():
    from psycopg_pool import ConnectionPool

    from ccm import db
    old = db._pool
    p = ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    db._pool = p
    try:
        yield
    finally:
        db._pool = old
        p.close()


FORM = {"name": "Newsletter", "consent_text": {"en": "I agree to receive the newsletter by email.",
                                               "de": "Ich möchte den Newsletter per E-Mail erhalten."},
        "text_version": "nl-2026-12", "fields": {"first_name": "required", "last_name": "off", "locale": "optional"},
        "allowed_origins": ["https://partner.example"], "default_locale": "de",
        "texts": {"de": {"title": "Unser Newsletter", "success": "Danke! Bitte bestätigen Sie die Anmeldung per E-Mail."}}}


def create_form(c, **kw) -> dict:
    r = c.post("/api/forms", json={**FORM, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def old_token(org: str, fid: str) -> str:
    from ccm.r_automation import form_token
    return form_token(org, fid, int(time.time()) - 30)


# ================================================================= Formulare
def test_form_submit_happy_path_creates_pending_consent_and_doi_mail(api, su):
    from ccm import w_automation
    from ccm.w_contacts import doi_token
    o = mk(su)
    A = o["org"]
    ca = api(o)
    g = group(su, A)
    f = create_form(ca, group_ids=[str(g)])
    assert f["double_opt_in"] is True and f["urls"]["page"].endswith(f"/f/{A}/{f['form_id']}")
    pub = public_client()
    page = pub.get(f"/f/{A}/{f['form_id']}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    csp = page.headers["content-security-policy"]
    assert "frame-ancestors 'self' https://partner.example" in csp and "default-src 'none'" in csp and "script" not in csp
    assert "<script" not in page.text and "http://" not in page.text.replace("https://", "")
    assert "Unser Newsletter" in page.text and "Ich möchte den Newsletter" in page.text           # Standardsprache de
    assert 'name="website"' in page.text and 'name="ts"' in page.text
    en = pub.get(f"/f/{A}/{f['form_id']}?lang=en")
    assert "Subscribe to our newsletter" in en.text and "I agree to receive" in en.text
    assert "?lang=de" in en.text and "?lang=vi" not in en.text      # Umschalter nur für Sprachen mit Einwilligungstext

    r = pub.post(f"/f/{A}/{f['form_id']}", data={"email": "Neu@Example.org", "first_name": "Minh", "consent": "1", "lang": "de",
                                                 "locale": "vi", "website": "", "ts": old_token(A, f["form_id"])})
    assert r.status_code == 200, r.text
    assert "Danke! Bitte bestätigen" in r.text
    k = su.execute("SELECT * FROM ccm.contacts WHERE org_id = %s AND email_norm = 'neu@example.org'", (A,)).fetchone()
    assert k["source"] == "form" and k["first_name"] == "Minh" and k["locale"] == "vi" and k["created_by"] is None
    cons = su.execute("SELECT * FROM ccm.consents WHERE contact_id = %s", (k["contact_id"],)).fetchall()
    assert [(x["status"], x["method"], x["text_version"]) for x in cons] == [("pending", "double_opt_in", "nl-2026-12")]
    assert cons[0]["evidence"]["form_id"] == f["form_id"] and str(cons[0]["ip_prefix"]).startswith("198.51.100.")
    sm = su.execute("SELECT * FROM ccm.system_mails WHERE org_id = %s", (A,)).fetchall()
    assert len(sm) == 1 and sm[0]["kind"] == "doi_confirm" and sm[0]["status"] == "queued" and sm[0]["locale"] == "vi"
    assert sm[0]["to_email"] == "Neu@Example.org"
    tok = su.execute("SELECT * FROM ccm.consent_tokens WHERE mail_id = %s", (sm[0]["mail_id"],)).fetchone()
    assert tok and tok["text_version"] == "nl-2026-12"
    # Gruppe erst nach Bestätigung
    assert not su.execute("SELECT 1 FROM ccm.contact_group_members WHERE contact_id = %s", (k["contact_id"],)).fetchall()
    with as_worker_pool():
        assert w_automation.form_confirm_round() == 0
    # Bestätigung über die bestehende Seite /c/... (Strang 020)
    c = pub.post(f"/c/{A}/{doi_token(sm[0]['mail_id'])}", data={"lang": "en"})
    assert c.status_code == 200 and "Thank you" in c.text
    with as_worker_pool():
        assert w_automation.form_confirm_round() >= 1
    assert su.execute("SELECT 1 FROM ccm.contact_group_members WHERE contact_id = %s AND group_id = %s", (k["contact_id"], g)).fetchone()
    st = ca.get(f"/api/forms/{f['form_id']}").json()["stats_30_days"]
    assert st["submissions"] == 1 and st["confirmation_sent"] == 1 and st["confirmed"] == 1
    # Protokoll ohne Adresse
    det = su.execute("SELECT details::text AS d FROM ccm.audit WHERE org_id = %s AND action = 'consent.doi_requested'", (A,)).fetchall()
    assert len(det) == 1 and "@" not in det[0]["d"]
    # Zweite Einsendung derselben Adresse: gleiche Antwort, keine zweite Mail (10-Minuten-Sperre bzw. schon bestätigt)
    r2 = pub.post(f"/f/{A}/{f['form_id']}", data={"email": "neu@example.org", "first_name": "X", "consent": "1",
                                                  "ts": old_token(A, f["form_id"])})
    assert r2.status_code == 200 and "Danke! Bitte bestätigen" in r2.text
    assert len(su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (A,)).fetchall()) == 1
    assert su.execute("SELECT first_name FROM ccm.contacts WHERE contact_id = %s", (k["contact_id"],)).fetchone()["first_name"] == "Minh"


def test_form_honeypot_fast_and_missing_token_rejected_silently(api, su):
    o = mk(su)
    A = o["org"]
    f = create_form(api(o))
    pub = public_client()
    url = f"/f/{A}/{f['form_id']}"
    base = {"email": "bot@example.org", "first_name": "Bot", "consent": "1"}
    hp = pub.post(url, data={**base, "website": "http://spam", "ts": old_token(A, f["form_id"])})
    assert hp.status_code == 200 and "Danke! Bitte bestätigen" in hp.text
    from ccm.r_automation import form_token
    fast = pub.post(url, data={**base, "ts": form_token(A, f["form_id"])})
    assert fast.status_code == 200 and "Danke! Bitte bestätigen" in fast.text
    forged = pub.post(url, data={**base, "ts": f"{int(time.time()) - 60}.AAAAAAAAAAAAAAAAAAAAAAAA"})
    assert forged.status_code == 200 and 'name="ts"' in forged.text and "Danke!" not in forged.text
    missing = pub.post(url, data=base)                    # z. B. einfacher HTML-Code: Seite erneut, Person bestätigt
    assert missing.status_code == 200 and 'value="bot@example.org"' in missing.text and 'name="ts"' in missing.text
    assert not su.execute("SELECT 1 FROM ccm.contacts WHERE org_id = %s", (A,)).fetchall()
    assert not su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (A,)).fetchall()
    s = su.execute("SELECT total, rejected FROM ccm.signup_form_stats WHERE form_id = %s", (f["form_id"],)).fetchone()
    assert s["rejected"] == 2 and s["total"] == 2
    # Eingabefehler: 422 mit Fehlertext, ohne Wirkung
    bad = pub.post(url, data={"email": "kein-mail", "first_name": "", "ts": old_token(A, f["form_id"])})
    assert bad.status_code == 422 and 'aria-invalid="true"' in bad.text
    assert not su.execute("SELECT 1 FROM ccm.contacts WHERE org_id = %s", (A,)).fetchall()
    # Pausiertes Formular und unbekannte Formulare
    api(o).patch(f"/api/forms/{f['form_id']}", json={"status": "paused"})
    assert pub.get(url).status_code == 503
    assert pub.get(f"/f/{A}/{uuid.uuid4()}").status_code == 404
    assert pub.get(f"/f/{A}/kein-uuid").status_code == 404


def test_form_origin_check_and_cors(api, su):
    o = mk(su)
    A = o["org"]
    f = create_form(api(o))
    fid = f["form_id"]
    pub = public_client()
    data = {"email": "partner@example.org", "first_name": "P", "consent": "1", "ts": old_token(A, fid)}
    evil = pub.post(f"/f/{A}/{fid}", data=data, headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert not su.execute("SELECT 1 FROM ccm.contacts WHERE org_id = %s", (A,)).fetchall()
    ok = pub.post(f"/f/{A}/{fid}", data=data, headers={"Origin": "https://partner.example"})
    assert ok.status_code == 200 and "Danke!" in ok.text
    assert pub.post(f"/f/{A}/{fid}", data={**data, "email": "n@example.org"}, headers={"Origin": "null"}).status_code == 200
    # CORS-Vorabanfrage
    pf = pub.options(f"/f/{A}/{fid}/submit", headers={"Origin": "https://partner.example", "Access-Control-Request-Method": "POST"})
    assert pf.status_code == 204 and pf.headers["access-control-allow-origin"] == "https://partner.example"
    pe = pub.options(f"/f/{A}/{fid}/submit", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert pe.status_code == 403 and "access-control-allow-origin" not in pe.headers
    # JSON
    tk = pub.get(f"/f/{A}/{fid}/token", headers={"Origin": "https://partner.example"})
    assert tk.status_code == 200 and tk.headers["access-control-allow-origin"] == "https://partner.example"
    assert tk.json()["min_fill_seconds"] >= 1
    js = pub.post(f"/f/{A}/{fid}/submit", headers={"Origin": "https://partner.example"},
                  json={"email": "json@example.org", "first_name": "J", "consent": True, "token": old_token(A, fid), "lang": "en"})
    assert js.status_code == 202 and js.headers["access-control-allow-origin"] == "https://partner.example"
    assert su.execute("SELECT 1 FROM ccm.contacts WHERE org_id = %s AND email_norm = 'json@example.org'", (A,)).fetchone()
    je = pub.post(f"/f/{A}/{fid}/submit", headers={"Origin": "https://evil.example"},
                  json={"email": "evil@example.org", "first_name": "E", "consent": True, "token": old_token(A, fid)})
    assert je.status_code == 403 and "access-control-allow-origin" not in je.headers
    assert pub.post(f"/f/{A}/{fid}/submit", json={"email": "x@example.org"}).status_code == 403    # ohne Origin keine JSON-Variante
    jt = pub.post(f"/f/{A}/{fid}/submit", headers={"Origin": "https://partner.example"},
                  json={"email": "t@example.org", "first_name": "T", "consent": True})
    assert jt.status_code == 422 and jt.json()["error"] == "token_invalid"
    assert not su.execute("SELECT 1 FROM ccm.contacts WHERE org_id = %s AND email_norm = 'evil@example.org'", (A,)).fetchone()
    # Ohne erlaubte Herkunft: nur die eigene Seite darf einbetten
    f2 = create_form(api(o), allowed_origins=[])
    csp = pub.get(f"/f/{A}/{f2['form_id']}").headers["content-security-policy"]
    assert "frame-ancestors 'self';" in csp


def test_form_suppressed_and_already_subscribed_no_doi(api, su):
    o = mk(su)
    A = o["org"]
    g = group(su, A)
    f = create_form(api(o), group_ids=[str(g)])
    pub = public_client()
    url = f"/f/{A}/{f['form_id']}"
    suppress(su, A, "complainer@example.org", "complaint", "all")
    suppress(su, A, "gone@example.org", "unsubscribed", "marketing")
    for e in ("complainer@example.org", "gone@example.org"):
        r = pub.post(url, data={"email": e, "first_name": "S", "consent": "1", "ts": old_token(A, f["form_id"])})
        assert r.status_code == 200 and "Danke! Bitte bestätigen" in r.text          # keine Auskunft
    assert not su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (A,)).fetchall()
    assert not su.execute("SELECT 1 FROM ccm.consents WHERE org_id = %s", (A,)).fetchall()
    # schon bestätigt: keine neue Mail, Gruppen sofort
    cid = person(su, A, "fan@example.org")
    consent(su, A, cid)
    r = pub.post(url, data={"email": "fan@example.org", "first_name": "F", "consent": "1", "ts": old_token(A, f["form_id"])})
    assert r.status_code == 200 and "Danke!" in r.text
    assert not su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (A,)).fetchall()
    assert su.execute("SELECT 1 FROM ccm.contact_group_members WHERE contact_id = %s AND group_id = %s", (cid, g)).fetchone()
    # Testmodus: nur freigegebene Testadressen erhalten die Bestätigungsmail
    t = mk(su, mode="internal_only")
    ft = create_form(api(t))
    pub.post(f"/f/{t['org']}/{ft['form_id']}", data={"email": "x@example.org", "first_name": "X", "consent": "1",
                                                      "ts": old_token(t["org"], ft["form_id"])})
    assert not su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (t["org"],)).fetchall()
    add_test_recipient(su, t["org"], "tester@example.org")
    pub.post(f"/f/{t['org']}/{ft['form_id']}", data={"email": "tester@example.org", "first_name": "T", "consent": "1",
                                                      "ts": old_token(t["org"], ft["form_id"])})
    assert len(su.execute("SELECT 1 FROM ccm.system_mails WHERE org_id = %s", (t["org"],)).fetchall()) == 1
    # Gesperrter Versand: Formular nicht verfügbar
    lk = mk(su, mode="locked")
    fl = create_form(api(lk))
    assert pub.get(f"/f/{lk['org']}/{fl['form_id']}").status_code == 503


def test_form_management_roles_isolation_embed_preview(api, su):
    a, b = mk(su), mk(su)
    ca = api(a)
    f = create_form(ca)
    fid = f["form_id"]
    assert api(b).get(f"/api/forms/{fid}").status_code == 404
    assert api(b).patch(f"/api/forms/{fid}", json={"name": "x"}).status_code == 404
    assert api(b).delete(f"/api/forms/{fid}").status_code == 404
    assert f"/f/{b['org']}/{fid}" and public_client().get(f"/f/{b['org']}/{fid}").status_code == 404   # anderer Mandant in der URL
    for role, can_write in (("viewer", False), ("sender", False), ("admin", True)):
        c = api(a, role)
        assert c.get("/api/forms").status_code == 200
        r = c.post("/api/forms", json={**FORM, "name": f"F {role}"})
        assert r.status_code == (201 if can_write else 403), (role, r.text)
    ca = api(a, "owner")
    bad = ca.post("/api/forms", json={**FORM, "allowed_origins": ["http://insecure.example"]})
    assert bad.status_code == 422 and bad.json()["details"]["fields"]["allowed_origins"] == "https_origin_required"
    assert ca.post("/api/forms", json={k: v for k, v in FORM.items() if k != "text_version"}).status_code == 422
    assert ca.post("/api/forms", json={**FORM, "group_ids": [str(group(su, b["org"]))]}).status_code == 422
    e = ca.get(f"/api/forms/{fid}/embed?lang=en").json()
    assert "<iframe" in e["iframe_html"] and f"/f/{a['org']}/{fid}?lang=en" in e["iframe_html"]
    assert 'name="website"' in e["html_form"] and 'name="consent"' in e["html_form"] and "<script" not in e["html_form"]
    p = ca.post("/api/forms/preview", json={**FORM, "lang": "de"})
    assert p.status_code == 200 and "Unser Newsletter" in p.json()["html"] and p.json()["languages"] == ["en", "de"]
    assert ca.delete(f"/api/forms/{fid}").status_code == 204
    assert ca.get(f"/api/forms/{fid}").status_code == 404


# ================================================================= Automationen
def test_welcome_on_group_add_respects_sending_mode(api, su):
    o = mk(su, mode="internal_only")
    A = o["org"]
    ca = api(o)
    g = group(su, A)
    early = person(su, A, "early@example.org")
    ca.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [str(early)]})      # vor der Aktivierung
    a = create_auto(ca, trigger_type="contact_added_to_group", trigger_config={"group_id": str(g)})
    assert "<script>" not in a["steps"][0]["body_html"]
    activate(ca, a)
    c1, c2 = person(su, A, "tester@example.org", locale="vi"), person(su, A, "extern@example.org")
    add_test_recipient(su, A, "tester@example.org")
    r = ca.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [str(c1), str(c2)]})
    assert r.status_code == 200 and r.json()["added"] == 2
    assert detect(a["automation_id"]) == 2
    assert detect(a["automation_id"]) == 0                                              # idempotent
    advance(A)
    rr = {x["email_norm"]: x for x in runs(su, a["automation_id"])}
    assert set(rr) == {"tester@example.org", "extern@example.org"}                     # early nicht
    assert rr["tester@example.org"]["status"] == "completed"
    assert rr["extern@example.org"]["status"] == "completed"
    assert rr["extern@example.org"]["history"][0]["outcome"] == "skipped"
    assert rr["extern@example.org"]["history"][0]["reason"] == "recipient_not_allowed_in_test_mode"
    msgs = auto_messages(su, a["automation_id"])
    assert len(msgs) == 1
    m = msgs[0]
    assert m["mode"] == "individual" and m["classification"] == "regular" and m["state"] == "queued"
    assert m["queued_by"] == o["user"] and m["created_by"] == o["user"] and m["recipient_contact_ids"] == [c1]
    assert m["subject"] == "Chào {{first_name}}"                                       # Sprachfassung des Kontakts
    jobs = su.execute("SELECT * FROM ccm.send_jobs WHERE message_id = %s", (m["message_id"],)).fetchall()
    assert len(jobs) == 1 and jobs[0]["status"] == "queued" and jobs[0]["recipient_norm"] == "tester@example.org"
    assert m["idempotency_key"] == (su.execute("SELECT md5(%s)::uuid AS u",
                                                        (f"auto:{rr['tester@example.org']['run_id']}:0",)).fetchone()["u"])
    # gesperrter Versand: Lauf wartet (blocked) und sendet nach Freigabe
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (A,))
    c3 = person(su, A, "later@example.org")
    ca.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [str(c3)]})
    assert detect(a["automation_id"]) == 1
    advance(A)
    r3 = [x for x in runs(su, a["automation_id"]) if x["email_norm"] == "later@example.org"][0]
    assert r3["status"] == "blocked" and r3["last_reason"] == "sending_locked" and len(auto_messages(su, a["automation_id"])) == 1
    su.execute("UPDATE ccm.orgs SET sending_mode = 'live', live_approved_by = 't', live_approved_at = now() WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE run_id = %s", (r3["run_id"],))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 2
    st = ca.get(f"/api/automations/{a['automation_id']}/stats").json()
    assert st["enrolled"] == 3 and st["completed"] == 3 and st["failed"] == 0 and st["emails_queued"] == 2
    lst = ca.get(f"/api/automations/{a['automation_id']}/runs").json()["items"]
    assert len(lst) == 3 and {x["email"] for x in lst} == {"tester@example.org", "extern@example.org", "later@example.org"}
    assert ca.get(f"/api/automations/{a['automation_id']}/runs?status=failed").json()["items"] == []
    # aktive Automation kann nicht geändert werden
    assert ca.patch(f"/api/automations/{a['automation_id']}", json={"name": "x"}).status_code == 409


def test_worker_rounds_and_consent_trigger(api, su, monkeypatch):
    from ccm import w_automation
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca, trigger_type="consent_granted")
    activate(ca, a)
    cid = person(su, A, "c@example.org")
    consent(su, A, cid, "pending")
    with as_worker_pool():
        w_automation.detect_round()
    assert runs(su, a["automation_id"]) == []
    consent(su, A, cid, "granted")
    su.execute("UPDATE ccm.automations SET detected_at = NULL WHERE automation_id = %s", (a["automation_id"],))
    with as_worker_pool():
        assert w_automation.detect_round() >= 1
        w_automation.advance_round()
    rr = runs(su, a["automation_id"])
    assert len(rr) == 1 and rr[0]["status"] == "completed" and rr[0]["instance_key"].startswith("consent:")
    assert len(auto_messages(su, a["automation_id"])) == 1


def test_birthday_once_per_year(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca, name="Geburtstag", trigger_type="birthday", trigger_config={"send_hour": 0})
    activate(ca, a)
    b = person(su, A, "bday@example.org")
    other = person(su, A, "other@example.org")
    su.execute("""UPDATE ccm.contacts SET birthday = ((now() AT TIME ZONE %s)::date - interval '30 years')::date WHERE contact_id = %s""",
               (TZ, b))
    su.execute("""UPDATE ccm.contacts SET birthday = ((now() AT TIME ZONE %s)::date - interval '30 years' + interval '3 days')::date
                   WHERE contact_id = %s""", (TZ, other))
    assert detect(a["automation_id"]) == 1
    year = su.execute("SELECT extract(year FROM now() AT TIME ZONE %s)::int AS y", (TZ,)).fetchone()["y"]
    rr = runs(su, a["automation_id"])
    assert [x["instance_key"] for x in rr] == [f"birthday:{year}"]
    # zweiter Durchlauf am selben Tag und erzwungen (Prüfpunkt zurückgesetzt): kein zweiter Lauf
    assert detect(a["automation_id"]) == 0
    su.execute("UPDATE ccm.automations SET checkpoint = NULL WHERE automation_id = %s", (a["automation_id"],))
    assert detect(a["automation_id"]) == 0
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1
    su.execute("UPDATE ccm.automations SET checkpoint = now() - interval '2 days' WHERE automation_id = %s", (a["automation_id"],))
    assert detect(a["automation_id"]) == 0
    assert len(runs(su, a["automation_id"])) == 1
    # Spalte birthday und Herkunft 'form' (070) vorhanden
    assert su.execute("SELECT count(*) AS n FROM ccm.contacts WHERE birthday IS NOT NULL AND org_id = %s", (A,)).fetchone()["n"] == 2


def test_marketing_automation_requires_consent_and_marketing_enabled(api, su):
    o = mk(su, marketing=False)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca, classification="marketing", name="Newsletter-Willkommen")
    r = ca.post(f"/api/automations/{a['automation_id']}/activate")
    assert r.status_code == 403 and r.json()["error"] == "marketing_locked"
    su.execute("UPDATE ccm.orgs SET marketing_enabled = true WHERE org_id = %s", (A,))
    activate(ca, a)
    no, yes = person(su, A, "noconsent@example.org"), person(su, A, "yes@example.org")
    consent(su, A, yes)
    e = ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(no), str(yes), str(uuid.uuid4())]})
    assert e.status_code == 200 and e.json() == {"enrolled": 2, "already_enrolled": 0, "not_found": 1}
    assert ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(yes)]}).json()["enrolled"] == 0
    advance(A)
    rr = {x["email_norm"]: x for x in runs(su, a["automation_id"])}
    assert rr["noconsent@example.org"]["history"][0]["outcome"] == "skipped"
    assert rr["noconsent@example.org"]["history"][0]["reason"] == "consent_missing"
    camps = su.execute("SELECT * FROM ccm.campaigns WHERE automation_id = %s", (a["automation_id"],)).fetchall()
    assert len(camps) == 1 and camps[0]["status"] == "sending" and camps[0]["confirmed_count"] == 1
    jobs = su.execute("SELECT * FROM ccm.send_jobs WHERE campaign_id = %s", (camps[0]["campaign_id"],)).fetchall()
    assert len(jobs) == 1 and jobs[0]["kind"] == "campaign" and jobs[0]["recipient_norm"] == "yes@example.org" and not jobs[0]["is_test"]
    assert not auto_messages(su, a["automation_id"])                                  # nie als reguläre Nachricht
    # Freischaltung entzogen: Lauf wartet, keine Kampagne
    su.execute("UPDATE ccm.orgs SET marketing_enabled = false WHERE org_id = %s", (A,))
    yes2 = person(su, A, "yes2@example.org")
    consent(su, A, yes2)
    ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(yes2)]})
    advance(A)
    r2 = [x for x in runs(su, a["automation_id"]) if x["email_norm"] == "yes2@example.org"][0]
    assert r2["status"] == "blocked" and r2["last_reason"] == "marketing_locked"
    assert len(su.execute("SELECT 1 FROM ccm.campaigns WHERE automation_id = %s", (a["automation_id"],)).fetchall()) == 1
    # Abgemeldet (Sperre marketing): übersprungen
    su.execute("UPDATE ccm.orgs SET marketing_enabled = true WHERE org_id = %s", (A,))
    suppress(su, A, "yes2@example.org", "unsubscribed", "marketing")
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE run_id = %s", (r2["run_id"],))
    advance(A)
    r2 = [x for x in runs(su, a["automation_id"]) if x["email_norm"] == "yes2@example.org"][0]
    assert r2["status"] == "completed" and r2["history"][-1]["reason"] == "suppressed"
    # Impressum fehlt: Kampagnenprüfung (campaign_blockers) -> Lauf scheitert ohne Versand
    su.execute("UPDATE ccm.orgs SET legal_name = NULL WHERE org_id = %s", (A,))
    yes3 = person(su, A, "yes3@example.org")
    consent(su, A, yes3)
    ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(yes3)]})
    advance(A)
    r3 = [x for x in runs(su, a["automation_id"]) if x["email_norm"] == "yes3@example.org"][0]
    assert r3["status"] == "failed" and r3["last_reason"] == "legal_info_missing"
    assert len(su.execute("SELECT 1 FROM ccm.campaigns WHERE automation_id = %s", (a["automation_id"],)).fetchall()) == 1


def test_owner_removed_blocks_send(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    activate(ca, a)
    cid = person(su, A, "x@example.org")
    assert ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(cid)]}).json()["enrolled"] == 1
    su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE org_id = %s AND user_id = %s", (A, o["user"]))
    advance(A)
    r = runs(su, a["automation_id"])[0]
    assert r["status"] == "blocked" and r["last_reason"] == "owner_not_permitted"
    au = su.execute("SELECT status, paused_reason FROM ccm.automations WHERE automation_id = %s", (a["automation_id"],)).fetchone()
    assert au["status"] == "paused" and au["paused_reason"] == "owner_not_permitted"
    assert not auto_messages(su, a["automation_id"])
    assert su.execute("SELECT 1 FROM ccm.audit WHERE org_id = %s AND action = 'automation.auto_paused'", (A,)).fetchone()
    # pausiert: keine weiteren Läufe werden fortgesetzt
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE automation_id = %s", (a["automation_id"],))
    assert advance(A) == []
    # Reaktivieren mit Benutzer ohne Rechte scheitert; Mitgliedschaft deaktiviert -> owner_not_member
    su.execute("UPDATE ccm.memberships SET role = 'owner' WHERE org_id = %s AND user_id = %s", (A, o["user"]))
    su.execute("UPDATE ccm.memberships SET status = 'disabled' WHERE org_id = %s AND user_id = %s", (A, o["user"]))
    assert su.execute("SELECT ccm.automation_owner_problem(%s,%s,'regular') AS p", (A, o["user"])).fetchone()["p"] == "owner_not_member"
    su.execute("UPDATE ccm.memberships SET status = 'active' WHERE org_id = %s AND user_id = %s", (A, o["user"]))
    activate(ca, a)
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE automation_id = %s", (a["automation_id"],))
    advance(A)
    assert runs(su, a["automation_id"])[0]["status"] == "completed" and len(auto_messages(su, a["automation_id"])) == 1
    # anderer Verantwortlicher ohne Senderechte: beim Anlegen abgelehnt
    v = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, display_name) VALUES ('https://id.test', %s, 'V')
                      RETURNING user_id""", (f"v-{uuid.uuid4()}",)).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,'viewer','t')", (A, v))
    r = ca.post("/api/automations", json={"name": "x", "trigger_type": "manual", "classification": "regular", "steps": [SEND],
                                          "owner_user_id": str(v)})
    assert r.status_code == 422 and r.json()["error"] == "owner_not_permitted"
    stranger = make_org(su, f"s-{uuid.uuid4().hex[:8]}")["user"]
    r = ca.post("/api/automations", json={"name": "x", "trigger_type": "manual", "classification": "regular", "steps": [SEND],
                                          "owner_user_id": str(stranger)})
    assert r.status_code == 422 and r.json()["details"]["reason"] == "owner_not_member"


def test_wait_condition_and_group_steps(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    g, g2 = group(su, A, "VIP"), group(su, A, "Begrüßt")
    steps = [{"type": "condition", "check": {"kind": "in_group", "group_id": str(g)}, "on_false": "end"},
             {"type": "wait", "duration": {"days": 1}},
             SEND,
             {"type": "add_to_group", "group_id": str(g2)},
             {"type": "end"}]
    a = create_auto(ca, steps=steps)
    activate(ca, a)
    inside, outside = person(su, A, "in@example.org"), person(su, A, "out@example.org")
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (A, g, inside))
    ca.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(inside), str(outside)]})
    advance(A)
    rr = {x["email_norm"]: x for x in runs(su, a["automation_id"])}
    assert rr["out@example.org"]["status"] == "completed" and rr["out@example.org"]["last_reason"] == "condition_not_met"
    ri = rr["in@example.org"]
    assert ri["status"] == "active" and ri["step_index"] == 2
    wait_h = su.execute("SELECT extract(epoch FROM (%s - now())) / 3600 AS h", (ri["next_at"],)).fetchone()["h"]
    assert 23 < wait_h <= 24
    assert not auto_messages(su, a["automation_id"])
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE run_id = %s", (ri["run_id"],))
    advance(A)
    ri = runs(su, a["automation_id"])[0]
    assert ri["status"] == "completed" and len(auto_messages(su, a["automation_id"])) == 1
    assert su.execute("SELECT 1 FROM ccm.contact_group_members WHERE group_id = %s AND contact_id = %s", (g2, inside)).fetchone()
    # Warten bis Wochentag/Uhrzeit in der Zeitzone der Organisation
    t = su.execute("""SELECT ccm.automation_wait_until(now(), '{"until":{"weekdays":[1],"time":"09:30"}}'::jsonb, %s) AS t""",
                   (TZ,)).fetchone()["t"]
    loc = su.execute("SELECT extract(isodow FROM %s AT TIME ZONE %s)::int AS d, to_char(%s AT TIME ZONE %s, 'HH24:MI') AS hm",
                     (t, TZ, t, TZ)).fetchone()
    assert loc["d"] == 1 and loc["hm"] == "09:30"
    # Eingabeprüfung der Schritte
    for bad in ([SEND] * 21, [{"type": "wait", "duration": {"days": 0}}], [{"type": "teleport"}],
                [{"type": "add_to_group", "group_id": str(uuid.uuid4())}],
                [{"type": "condition", "check": {"kind": "in_group", "group_id": str(g)}, "on_false": {"goto": 0}}],
                [{"type": "send_email", "subject": "a\nb", "body_html": "x"}]):
        r = ca.post("/api/automations", json={"name": "x", "trigger_type": "manual", "classification": "regular", "steps": bad})
        assert r.status_code == 422, bad
    nosend = create_auto(ca, steps=[{"type": "end"}])
    r = ca.post(f"/api/automations/{nosend['automation_id']}/activate")
    assert r.status_code == 422 and r.json()["details"]["fields"]["steps"] == "send_email_required"
    assert ca.post("/api/automations", json={"name": "x", "trigger_type": "date_field", "classification": "regular",
                                             "trigger_config": {"field": "Bad Field"}, "steps": [SEND]}).status_code == 422


def test_scheduled_for_contact_interface(api, su):
    o, other = mk(su), mk(su)
    A = o["org"]
    ca = api(o)
    tpl = {x["key"]: x for x in ca.get("/api/automations/templates").json()["items"]}
    assert set(tpl) == {"welcome", "birthday", "reminder"} and tpl["reminder"]["trigger_type"] == "scheduled_for_contact"
    a = create_auto(ca, name="Erinnerung", trigger_type="scheduled_for_contact", steps=tpl["reminder"]["steps"])
    cid = person(su, A, "guest@example.org", locale="de")
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (A,))
        with pytest.raises(psycopg.Error, match="ccm:invalid_state"):            # Entwurf
            app.execute("SELECT ccm.automation_enqueue(%s,%s,%s, now() + interval '1 day', '{}')", (A, a["automation_id"], cid))
    activate(ca, a)
    ctx = '{"key":"event:42:24h","title":"Sommerfest <Garten>","date":"2027-06-01"}'
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (A,))
        r1 = app.execute("SELECT ccm.automation_enqueue(%s,%s,%s, now() + interval '2 days', %s) AS r",
                         (A, a["automation_id"], cid, ctx)).fetchone()["r"]
        r2 = app.execute("SELECT ccm.automation_enqueue(%s,%s,%s, now() + interval '1 day', %s) AS r",
                         (A, a["automation_id"], cid, ctx)).fetchone()["r"]
        assert r1 == r2                                                            # idempotent, Termin übernommen
        with pytest.raises(psycopg.Error, match="ccm:forbidden"):                  # fremder Mandant
            app.execute("SELECT ccm.automation_enqueue(%s,%s,%s, now(), '{}')", (other["org"], a["automation_id"], cid))
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (other["org"],))
        with pytest.raises(psycopg.Error, match="ccm:not_found"):
            app.execute("SELECT ccm.automation_enqueue(%s,%s,%s, now(), '{}')", (other["org"], a["automation_id"], cid))
    run = runs(su, a["automation_id"])[0]
    h = su.execute("SELECT extract(epoch FROM (%s - now())) / 3600 AS h", (run["next_at"],)).fetchone()["h"]
    assert 23 < h <= 24 and run["instance_key"] == "sched:event:42:24h"
    assert advance(A) == []                                                        # noch nicht fällig
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE run_id = %s", (r1,))
    advance(A)
    m = auto_messages(su, a["automation_id"])[0]
    assert m["subject"] == "Erinnerung: Sommerfest <Garten>"
    assert "Sommerfest &lt;Garten&gt; am 2027-06-01" in m["body_html"] and "{{first_name}}" in m["body_html"]
    # Worker darf die Schnittstelle ebenfalls nutzen
    assert worker("SELECT ccm.automation_enqueue(%s,%s,%s, now(), '{\"key\":\"w\"}') AS r", (A, a["automation_id"], cid))[0]["r"]


def test_tenant_isolation_and_roles(api, su):
    a_, b_ = mk(su), mk(su)
    ca, cb = api(a_), api(b_)
    au = create_auto(ca)
    aid = au["automation_id"]
    for m, url in (("get", f"/api/automations/{aid}"), ("patch", f"/api/automations/{aid}"), ("delete", f"/api/automations/{aid}"),
                   ("post", f"/api/automations/{aid}/activate"), ("get", f"/api/automations/{aid}/runs"),
                   ("get", f"/api/automations/{aid}/stats"), ("post", f"/api/automations/{aid}/enroll"),
                   ("post", f"/api/automations/{aid}/test")):
        kw = {"json": {"name": "x", "contact_ids": [str(uuid.uuid4())], "email": "t@example.org"}} if m in ("patch", "post") else {}
        r = getattr(cb, m)(url, **kw)
        assert r.status_code == 404, (m, url, r.status_code, r.text)
    assert cb.get("/api/automations").json()["items"] == []
    # fremde Gruppe als Auslöser
    gb = group(su, b_["org"])
    r = ca.post("/api/automations", json={"name": "x", "trigger_type": "contact_added_to_group", "classification": "regular",
                                          "trigger_config": {"group_id": str(gb)}, "steps": [SEND]})
    assert r.status_code == 422
    # Kontakt eines anderen Mandanten lässt sich nicht einschreiben
    activate(ca, au)
    cb_contact = person(su, b_["org"], "b@example.org")
    assert ca.post(f"/api/automations/{aid}/enroll", json={"contact_ids": [str(cb_contact)]}).json()["not_found"] == 1
    # RLS direkt
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (b_["org"],))
        assert app.execute("SELECT count(*) AS n FROM ccm.automations WHERE automation_id = %s", (aid,)).fetchone()["n"] == 0
        assert app.execute("SELECT count(*) AS n FROM ccm.automation_runs WHERE automation_id = %s", (aid,)).fetchone()["n"] == 0
        with pytest.raises(psycopg.Error):
            app.execute("UPDATE ccm.automations SET status = 'active'")            # Status nur über Funktionen
    # Rollen
    for role, write in (("viewer", False), ("sender", False), ("admin", True)):
        c = api(a_, role)
        assert c.get("/api/automations").status_code == 200
        assert c.get("/api/automations/features").json()["can_write"] is write
        r = c.post("/api/automations", json={"name": f"R {role}", "trigger_type": "manual", "classification": "regular", "steps": [SEND]})
        assert r.status_code == (201 if write else 403), (role, r.text)
        assert c.post(f"/api/automations/{aid}/pause").status_code == (200 if write else 403)
        if write:
            assert c.post(f"/api/automations/{aid}/activate").status_code == 200
    perms = {(x["role"], x["permission"]) for x in su.execute(
        "SELECT role, permission FROM ccm.role_permissions WHERE permission IN ('automation.read','automation.write','forms.write')")}
    assert perms == {(r, "automation.read") for r in ("owner", "admin", "sender", "viewer")} | \
        {(r, p) for r in ("owner", "admin") for p in ("automation.write", "forms.write")}
    f = api(a_).get("/api/automations/features").json()
    assert f["enabled"] is True and f["max_steps"] == 20


def test_test_send_only_to_test_recipients(api, su):
    o = mk(su, mode="internal_only", marketing=True)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    r = ca.post(f"/api/automations/{a['automation_id']}/test", json={"email": "fremd@example.org"})
    assert r.status_code == 422 and r.json()["details"]["blockers"][0]["code"] == "recipient_not_allowed_in_test_mode"
    add_test_recipient(su, A, "team@example.org")
    r = ca.post(f"/api/automations/{a['automation_id']}/test", json={"email": "team@example.org"})
    assert r.status_code == 202, r.text
    m = su.execute("SELECT * FROM ccm.messages WHERE message_id = %s", (r.json()["message_id"],)).fetchone()
    assert m["mode"] == "conversation" and m["state"] == "queued" and m["subject"] == "[Test] Willkommen Test"
    mk_ = create_auto(ca, classification="marketing")
    r = ca.post(f"/api/automations/{mk_['automation_id']}/test", json={"email": "team@example.org"})
    assert r.status_code == 202 and r.json()["queued"] == 1, r.text
    j = su.execute("SELECT * FROM ccm.send_jobs WHERE campaign_id = %s", (r.json()["campaign_id"],)).fetchall()
    assert len(j) == 1 and j[0]["is_test"]
    assert api(o, "viewer").post(f"/api/automations/{a['automation_id']}/test", json={"email": "team@example.org"}).status_code == 403


def test_contact_source_form_check_and_feature_placeholder(su):
    o = mk(su)
    defn = su.execute("""SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conrelid = 'ccm.contacts'::regclass
                          AND contype = 'c' AND pg_get_constraintdef(oid) ~ 'source = ANY|source IN'""").fetchall()
    assert defn and all("'form'" in x["d"] and "'manual'" in x["d"] and "'import'" in x["d"] for x in defn)
    su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, source) VALUES (%s,'f@example.org','f@example.org','form')""",
               (o["org"],))
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, source) VALUES (%s,'g@example.org','g@example.org','bogus')""",
                   (o["org"],))
    assert su.execute("SELECT ccm.org_feature(%s,'automation') AS f", (o["org"],)).fetchone()["f"] is True
    # neue Tabellen: RLS FORCE
    for t in ("signup_forms", "signup_form_stats", "form_signups", "automations", "automation_runs"):
        r = su.execute("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = %s::regclass", (f"ccm.{t}",)).fetchone()
        assert r["relrowsecurity"] and r["relforcerowsecurity"], t
    assert re.match(r"^\d+\.", __import__("ccm.r_automation", fromlist=["form_token"]).form_token(o["org"], str(uuid.uuid4())))
