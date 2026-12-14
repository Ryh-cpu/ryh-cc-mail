"""Strang Kontakte und Einwilligung: Gruppen, Export, Einwilligung (Nachweis, Widerruf, Double-Opt-in mit Worker),
Abmeldung (RFC 8058), Sperrliste, Auskunft/Vergessen, Mandantentrennung und Rechte.
Resend ist in allen Tests gemockt (monkeypatch auf ccm.resend.send) – kein echter Versand."""
from __future__ import annotations

import csv
import io
import json
import re
import uuid
from contextlib import contextmanager
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, add_test_recipient, connect, contact


def as_app(org: str | None):
    c = connect("ccm_app")
    if org:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return c


@contextmanager
def as_worker_pool():
    """Worker-Runde mit der Rolle ccm_worker (wie im Betrieb), danach wieder der API-Pool."""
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


def public_client():
    from fastapi.testclient import TestClient

    from ccm import app as A
    return TestClient(A.app, base_url="https://testserver")   # ohne Sitzung, ohne X-CCM-Request


def grant(su, org: str, cid, status: str = "granted", method: str = "form"):
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version)
                  VALUES (%s,%s,'marketing',%s,clock_timestamp(),%s,'v1')""", (org, cid, status, method))


def seal_sender(su, o: dict):
    from ccm.security import seal
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_test_key", str(o["sender"])), o["sender"]))


def audit_details(su, org: str, action: str) -> list[str]:
    return [r["d"] for r in su.execute("SELECT details::text AS d FROM ccm.audit WHERE org_id = %s AND action = %s ORDER BY id",
                                        (org, action)).fetchall()]


# ------------------------------------------------------------------ Gruppen
def test_groups_crud_members_and_isolation(api, orgs, su):
    a, b = orgs
    ca, cb = api(a), api(b)
    c1, c2 = contact(su, a["org"], "g1@a.test"), contact(su, a["org"], "g2@a.test")
    cx = contact(su, b["org"], "gx@b.test")
    r = ca.post("/api/contact-groups", json={"name": "Board", "description": "Vorstand"})
    assert r.status_code == 201, r.text
    gid = r.json()["group_id"]
    assert r.json()["member_count"] == 0
    assert ca.post("/api/contact-groups", json={"name": "Board"}).json()["error"] == "group_exists"
    assert ca.post("/api/contact-groups", json={"name": " "}).status_code == 422
    assert ca.post("/api/contact-groups", json={"name": "x" * 81}).status_code == 422
    assert ca.post("/api/contact-groups", json={"name": "ok", "description": 5}).status_code == 422

    r = ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": [str(c1), str(c2), str(cx), str(c1)]})
    assert r.json() == {"added": 2, "already_member": 0, "not_found": 1}        # fremde ID zählt als nicht gefunden
    assert ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": [str(c1)]}).json()["already_member"] == 1
    assert ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": []}).status_code == 422
    assert ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": ["nope"]}).status_code == 422
    too_many = [str(uuid.uuid4()) for _ in range(1001)]
    assert ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": too_many}).status_code == 422
    assert ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": too_many[:1000]}).json()["not_found"] == 1000

    p1 = ca.get(f"/api/contact-groups/{gid}/members?limit=1").json()
    assert len(p1["items"]) == 1 and p1["total"] == 2 and p1["next_cursor"]
    p2 = ca.get(f"/api/contact-groups/{gid}/members", params={"limit": 1, "cursor": p1["next_cursor"]}).json()
    assert {p1["items"][0]["contact_id"], p2["items"][0]["contact_id"]} == {str(c1), str(c2)} and p2["next_cursor"] is None
    assert "added_at" in p1["items"][0] and "marketing_consent" in p1["items"][0]

    # Mandantentrennung
    assert cb.get(f"/api/contact-groups/{gid}").status_code == 404
    assert cb.get(f"/api/contact-groups/{gid}/members").status_code == 404
    assert cb.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": [str(cx)]}).status_code == 404
    assert cb.patch(f"/api/contact-groups/{gid}", json={"name": "X"}).status_code == 404
    assert cb.delete(f"/api/contact-groups/{gid}").status_code == 404
    assert cb.get("/api/contact-groups").json()["items"] == []

    assert ca.patch(f"/api/contact-groups/{gid}", json={"name": "Vorstand"}).json()["name"] == "Vorstand"
    grant(su, a["org"], c1)
    g = ca.get("/api/contact-groups").json()["items"][0]
    assert g["member_count"] == 2 and g["marketing_allowed_count"] is None     # Liste: nicht berechnet
    g = ca.get(f"/api/contact-groups/{gid}").json()
    assert g["member_count"] == 2 and g["marketing_allowed_count"] == 1
    assert ca.post(f"/api/contact-groups/{gid}/members/remove", json={"contact_ids": [str(c1), str(cx)]}).json() == {"removed": 1}
    assert ca.delete(f"/api/contact-groups/{gid}").status_code == 204
    assert ca.get(f"/api/contact-groups/{gid}").status_code == 404
    assert ca.get(f"/api/contacts/{c1}").status_code == 200      # Kontakte bleiben


# ------------------------------------------------------------------ Rechte
def test_permissions_by_role(api, orgs, su):
    a, _ = orgs
    cid = contact(su, a["org"], "r@a.test")
    rec = {"method": "form", "text_version": "v1", "note": "paper form"}
    v = api(a, "viewer")
    assert v.get("/api/contact-groups").status_code == 200
    assert v.get(f"/api/contacts/{cid}/consents").status_code == 200
    assert v.get(f"/api/contacts/{cid}/activity").status_code == 200
    assert v.get("/api/suppressions").status_code == 200
    assert v.post("/api/contact-groups", json={"name": "X"}).status_code == 403
    assert v.post(f"/api/contacts/{cid}/consents/withdraw", json={}).status_code == 403
    assert v.post("/api/suppressions", json={"email": "s@a.test"}).status_code == 403
    s = api(a, "sender")
    assert s.post("/api/contact-groups", json={"name": "X"}).status_code == 201
    assert s.post(f"/api/contacts/{cid}/consents/withdraw", json={}).status_code == 200
    for r in (s.get("/api/contacts/export/csv"), s.post(f"/api/contacts/{cid}/consents", json=rec),
              s.post(f"/api/contacts/{cid}/consents/double-opt-in", json={"text_version": "v1"}),
              s.get(f"/api/contacts/{cid}/data-export"), s.post(f"/api/contacts/{cid}/forget", json={"confirm_email": "r@a.test"}),
              s.post("/api/suppressions", json={"email": "s@a.test"}),
              s.post("/api/suppressions/remove", json={"email": "s@a.test", "scope": "all", "confirm": True})):
        assert r.status_code == 403, r.text
    adm = api(a, "admin")
    assert {"contacts.export", "contacts.consent", "suppressions.manage"} <= set(adm.get("/api/me").json()["permissions"])
    assert adm.get("/api/contacts/export/csv").status_code == 200
    assert adm.post(f"/api/contacts/{cid}/consents", json=rec).status_code == 201


# ------------------------------------------------------------------ Export
def test_export_csv(api, orgs, su):
    a, b = orgs
    ca = api(a)
    e1 = contact(su, a["org"], "e1@a.test", tags=["vip"])
    su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, last_name, organisation, relationship)
                  VALUES (%s,'e2@a.test','e2@a.test','=HYPERLINK("http://x")','@evil','+1 Org','partner')""", (a["org"],))
    contact(su, b["org"], "other@b.test")
    grant(su, a["org"], e1)
    r = ca.get("/api/contacts/export/csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    assert r.content.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    head = rows[0]
    assert head[0] == "email" and "marketing_consent" in head
    by = {x[0]: dict(zip(head, x)) for x in rows[1:]}
    assert set(by) == {"e1@a.test", "e2@a.test"}
    assert by["e2@a.test"]["first_name"] == "'=HYPERLINK(\"http://x\")" and by["e2@a.test"]["last_name"] == "'@evil"
    assert by["e2@a.test"]["organisation"] == "'+1 Org"
    assert by["e1@a.test"]["marketing_consent"] == "granted" and by["e1@a.test"]["tags"] == "vip"

    def emails(q):
        rr = ca.get("/api/contacts/export/csv", params=q)
        assert rr.status_code == 200, rr.text
        return {x[0] for x in list(csv.reader(io.StringIO(rr.content.decode("utf-8-sig"))))[1:]}
    assert emails({"consent": "granted"}) == {"e1@a.test"}
    assert emails({"consent": "none"}) == {"e2@a.test"}
    assert emails({"tag": "vip"}) == {"e1@a.test"}
    assert emails({"relationship": "partner"}) == {"e2@a.test"}
    gid = ca.post("/api/contact-groups", json={"name": "Exp"}).json()["group_id"]
    ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": [str(e1)]})
    assert emails({"group_id": gid}) == {"e1@a.test"}
    assert ca.get("/api/contacts/export/csv?consent=bogus").status_code == 422
    assert ca.get("/api/contacts/export/csv?group_id=nope").status_code == 422
    det = audit_details(su, a["org"], "contacts.exported")
    assert det and all("@" not in d for d in det) and json.loads(det[0])["count"] == 2


def test_csv_safe_unit():
    from ccm.r_contacts import csv_safe
    assert [csv_safe(x) for x in ("=1", "+1", "-1", "@a", "\t1", "ok", None)] == ["'=1", "'+1", "'-1", "'@a", "'\t1", "ok", ""]


# ------------------------------------------------------------------ Einwilligung
def test_consent_record_withdraw_and_policies(api, orgs, su):
    a, b = orgs
    ca, cb = api(a), api(b)
    cid = contact(su, a["org"], "c@a.test")
    base = {"method": "form", "text_version": "nl-2026-12", "note": "Signed paper form at member meeting"}
    url = f"/api/contacts/{cid}/consents"
    assert ca.post(url, json={**base, "method": "double_opt_in"}).status_code == 422
    assert ca.post(url, json={k: v for k, v in base.items() if k != "note"}).json()["details"]["fields"]["note"] == "required"
    assert ca.post(url, json={**base, "text_version": ""}).status_code == 422
    assert ca.post(url, json={**base, "obtained_at": "2999-01-01T00:00:00Z"}).status_code == 422
    assert ca.post(url, json={**base, "obtained_at": "yesterday"}).status_code == 422
    assert ca.post(url, json={**base, "status": "withdrawn"}).status_code == 422
    assert cb.post(url, json=base).status_code == 404
    assert cb.get(url).status_code == 404
    assert ca.get(f"/api/contacts/{uuid.uuid4()}/consents").status_code == 404

    assert ca.get(url).json()["current"]["status"] == "none"
    r = ca.post(url, json={**base, "evidence_ref": "Folder 3", "obtained_at": "2026-11-30T10:00:00Z"})
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["current"]["status"] == "granted" and v["marketing_allowed"] is True
    assert v["items"][0]["evidence"]["note"] == base["note"] and v["items"][0]["text_version"] == "nl-2026-12"
    with as_app(a["org"]) as c:
        assert c.execute("SELECT ccm.marketing_allowed(%s,%s) AS ok", (a["org"], cid)).fetchone()["ok"] is True
    with as_app(b["org"]) as c:      # org_guard: fremder Mandant -> false
        assert c.execute("SELECT ccm.marketing_allowed(%s,%s) AS ok", (a["org"], cid)).fetchone()["ok"] is False

    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,'c@a.test'), 'manual', 'marketing')",
               (a["org"], a["org"]))
    assert ca.get(url).json()["marketing_allowed"] is False
    su.execute("DELETE FROM ccm.suppressions WHERE org_id = %s", (a["org"],))
    assert ca.get(url).json()["marketing_allowed"] is True

    w = ca.post(f"{url}/withdraw", json={"note": "asked by phone"}).json()
    assert w["current"]["status"] == "withdrawn" and w["current"]["method"] == "manual_withdrawal" and w["marketing_allowed"] is False
    assert len(w["items"]) == 2
    assert len(ca.post(f"{url}/withdraw", json={}).json()["items"]) == 2          # idempotent
    assert ca.post(f"{url}/withdraw", json={"note": 5}).status_code == 422
    assert audit_details(su, a["org"], "consent.withdrawn")

    # Die API-Rolle kann keine DOI-Bestätigung fälschen und keine Einwilligung für fremde Kontakte schreiben
    bcid = contact(su, b["org"], "z@b.test")
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method) VALUES (%s,%s,'marketing','granted','double_opt_in')",
                  (a["org"], cid))
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method) VALUES (%s,%s,'marketing','granted','form')",
                  (a["org"], bcid))


def test_marketing_audience(su, orgs):
    a, b = orgs
    A = a["org"]
    m1 = contact(su, A, "m1@a.test", tags=["news"])
    m2 = contact(su, A, "m2@a.test")
    m3 = contact(su, A, "m3@a.test", tags=["news"])
    contact(su, A, "m4@a.test", tags=["news"])                 # ohne Einwilligung
    m5 = contact(su, A, "m5@a.test", tags=["news"])
    m6 = contact(su, A, "m6@a.test", tags=["news"])
    for x in (m1, m2, m3, m5, m6):
        grant(su, A, x)
    grant(su, A, m3, "withdrawn", "manual_withdrawal")
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,'m5@a.test'), 'complaint', 'all')", (A, A))
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s,'m6@a.test'), 'unsubscribed', 'marketing')", (A, A))
    gid = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'G') RETURNING group_id", (A,)).fetchone()["group_id"]
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (A, gid, m2))
    contact(su, b["org"], "m1@a.test", tags=["news"])          # gleiche Adresse beim anderen Mandanten

    def aud(c, groups, tags, org=A):
        return sorted(r["email_norm"] for r in c.execute("SELECT * FROM ccm.marketing_audience(%s,%s,%s)", (org, groups, tags)).fetchall())
    with connect("ccm_worker") as w:
        assert aud(w, None, ["news"]) == ["m1@a.test"]
        assert aud(w, [gid], None) == ["m2@a.test"]
        assert aud(w, [gid], ["news"]) == ["m1@a.test", "m2@a.test"]
        assert aud(w, None, None) == aud(w, [], []) == []          # keine Auswahl = niemand (nie „alle Kontakte“)
        row = w.execute("SELECT * FROM ccm.marketing_audience(%s,NULL,%s)", (A, ["news"])).fetchone()
        assert set(row) == {"contact_id", "email", "email_norm", "first_name", "last_name", "salutation", "locale"}
        assert w.execute("SELECT ccm.marketing_allowed(%s,%s) AS ok", (A, m5)).fetchone()["ok"] is False
        assert w.execute("SELECT ccm.marketing_allowed(%s,%s) AS ok", (A, m6)).fetchone()["ok"] is False
    with as_app(A) as c:
        assert aud(c, None, ["news"]) == ["m1@a.test"]
    with as_app(b["org"]) as c:
        assert aud(c, None, ["news"]) == []                    # org_guard


# ------------------------------------------------------------------ Double-Opt-in
def test_double_opt_in_flow(api, orgs, su, monkeypatch):
    from ccm import resend, w_contacts
    a, b = orgs
    A = a["org"]
    ca = api(a)
    seal_sender(su, a)
    cid = contact(su, A, "doi@a.test")
    su.execute("UPDATE ccm.contacts SET locale = 'vi' WHERE contact_id = %s", (cid,))
    url = f"/api/contacts/{cid}/consents/double-opt-in"
    r = ca.post(url, json={"text_version": "nl-v1"})                  # internal_only, keine Testadresse
    assert r.status_code == 422 and r.json()["details"]["blockers"][0]["code"] == "recipient_not_allowed_in_test_mode"
    add_test_recipient(su, A, "doi@a.test")
    assert ca.post(url, json={}).status_code == 422
    assert ca.post(url, json={"text_version": "v1", "locale": "fr"}).status_code == 422
    assert api(b).post(url, json={"text_version": "nl-v1"}).status_code == 404
    r = ca.post(url, json={"text_version": "nl-v1"})
    assert r.status_code == 202, r.text
    mail_id = r.json()["mail_id"]
    assert r.json()["locale"] == "vi"
    assert ca.post(url, json={"text_version": "nl-v1"}).status_code == 429
    v = ca.get(f"/api/contacts/{cid}/consents").json()
    assert v["current"]["status"] == "pending" and v["marketing_allowed"] is False
    assert v["double_opt_in"]["mail_status"] == "queued" and v["double_opt_in"]["state"] == "waiting"

    sent = []

    def fake_send(key, payload, idem, transport=None):
        sent.append((key, payload, idem))
        return "sent", f"re_{len(sent)}", None
    monkeypatch.setattr(resend, "send", fake_send)
    with as_worker_pool():
        w_contacts.system_mail_round()
    mine = [s for s in sent if s[2] == f"ccm-sys-{mail_id}"]
    assert len(mine) == 1
    key, payload, _ = mine[0]
    assert key == "re_test_key" and payload["to"] == ["doi@a.test"] and payload["from"].endswith(f"<hallo@notify.{A}.test>")
    assert "Vui lòng xác nhận" in payload["subject"] and "<script" not in payload["html"]
    m = re.search(r"/c/([a-z0-9-]+)/([A-Za-z0-9_-]+)", payload["text"])
    assert m and m.group(1) == A
    tok = m.group(2)
    row = su.execute("SELECT status, payload::text AS p, provider_email_id FROM ccm.system_mails WHERE mail_id = %s", (mail_id,)).fetchone()
    assert row["status"] == "sent" and tok not in row["p"] and row["provider_email_id"]
    assert tok.encode() not in b"".join(bytes(x["token_hash"]) for x in su.execute("SELECT token_hash FROM ccm.consent_tokens").fetchall())
    n_before = len(sent)
    with as_worker_pool():
        w_contacts.system_mail_round()
    assert not [s for s in sent[n_before:] if s[2] == f"ccm-sys-{mail_id}"]     # nicht doppelt

    pub = public_client()
    g = pub.get(f"/c/{A}/{tok}")
    assert g.status_code == 200 and g.headers["content-type"].startswith("text/html")
    csp = g.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "nonce-" in csp and "script" not in csp and "<script" not in g.text
    assert "Xác nhận" in g.text                                               # Sprache des Kontakts
    assert "Confirm your subscription" in pub.get(f"/c/{A}/{tok}?lang=en").text
    assert ca.get(f"/api/contacts/{cid}/consents").json()["current"]["status"] == "pending"   # GET bestätigt nicht
    p = pub.post(f"/c/{A}/{tok}", data={"lang": "en"})
    assert p.status_code == 200 and "Thank you" in p.text
    v = ca.get(f"/api/contacts/{cid}/consents").json()
    assert v["current"]["status"] == "granted" and v["current"]["method"] == "double_opt_in" and v["marketing_allowed"] is True
    assert v["items"][0]["text_version"] == "nl-v1" and v["double_opt_in"]["state"] == "confirmed"
    p2 = pub.post(f"/c/{A}/{tok}", data={"lang": "de"})
    assert p2.status_code == 200 and "Bereits bestätigt" in p2.text
    assert pub.get(f"/c/{A}/{'x' * 43}").status_code == 404
    assert pub.post(f"/c/{A}/{'x' * 43}").status_code == 404
    assert pub.get(f"/c/{b['org']}/{tok}").status_code == 404
    assert pub.get(f"/c/{A}/short").status_code == 404
    assert ca.post(url, json={"text_version": "nl-v2"}).json()["error"] == "consent_already_granted"
    det = audit_details(su, A, "consent.doi_confirmed")
    assert len(det) == 1 and "@" not in det[0]


def test_double_opt_in_blocked_when_locked(api, orgs, su, monkeypatch):
    from ccm import resend, w_contacts
    a, _ = orgs
    A = a["org"]
    ca = api(a)
    seal_sender(su, a)
    cid = contact(su, A, "lock@a.test")
    add_test_recipient(su, A, "lock@a.test")
    r = ca.post(f"/api/contacts/{cid}/consents/double-opt-in", json={"text_version": "v1", "locale": "de"})
    assert r.status_code == 202
    mail_id = r.json()["mail_id"]
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (A,))
    calls = []
    monkeypatch.setattr(resend, "send", lambda *x, **k: calls.append(x[2]) or ("sent", "re_x", None))
    with as_worker_pool():
        w_contacts.system_mail_round()
    assert f"ccm-sys-{mail_id}" not in calls
    row = su.execute("SELECT status, last_error FROM ccm.system_mails WHERE mail_id = %s", (mail_id,)).fetchone()
    assert row == {"status": "blocked", "last_error": "sending_locked"}
    assert ca.post(f"/api/contacts/{cid}/consents/double-opt-in", json={"text_version": "v1"}).json()["error"] == "sending_locked"
    # Token der nicht versandten Anfrage ist ungültig
    tok = w_contacts.doi_token(mail_id)
    assert public_client().get(f"/c/{A}/{tok}").status_code == 410


def test_doi_mail_texts_all_locales():
    from ccm.w_contacts import doi_mail
    org = {"display_name": "Org <b>", "primary_color": "#112233", "legal_name": "Org Ltd", "legal_address": "Hanoi"}
    for loc, word in (("en", "confirm"), ("de", "bestätigen"), ("vi", "xác nhận")):
        m = doi_mail(org, loc, "Lan", "https://x.test/c/o/tok", None)
        assert word in m["subject"].lower() and "https://x.test/c/o/tok" in m["html"] and "Org &lt;b&gt;" in m["html"]
        assert "Org Ltd" in m["html"] and "Hanoi" in m["text"]


# ------------------------------------------------------------------ Abmeldung
def test_unsubscribe_pages_and_one_click(api, orgs, su):
    from ccm import unsub
    a, b = orgs
    A = a["org"]
    api(a)
    pub = public_client()
    cid = contact(su, A, "u@a.test")
    grant(su, A, cid)
    path = urlparse(unsub.url(A, "u@a.test", "marketing")).path
    tok = path.rsplit("/", 1)[1]
    ref = unsub.email_ref("u@a.test")
    assert pub.get(path[:-4] + "AAAA").status_code == 404                      # falsches Token
    assert pub.post(path[:-4] + "AAAA", content=b"List-Unsubscribe=One-Click").status_code == 404
    assert pub.get(path.replace(f"/u/{A}/", f"/u/{b['org']}/")).status_code == 404   # anderer Mandant
    assert pub.get(path.replace("/marketing/", "/all/")).status_code == 404     # Token gilt nur für seinen Scope
    assert pub.get(f"/u/{A}/weekly/{ref}/{tok}").status_code == 404
    assert pub.get(f"/u/{A}/marketing/%21%21%21/{tok}").status_code == 404
    assert pub.get(f"/u/{A}/marketing/{unsub.email_ref('x@a.test')}/{tok}").status_code == 404

    g = pub.get(path, headers={"Accept-Language": "de-DE,de;q=0.9,en;q=0.5"})
    assert g.status_code == 200 and "Abmelden" in g.text and "u***@a.test" in g.text and "u@a.test" not in g.text
    assert "nonce-" in g.headers["content-security-policy"]
    assert "Hủy đăng ký" in pub.get(path + "?lang=vi").text
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s", (A,)).fetchone()["n"] == 0

    r = pub.post(path, content=b"List-Unsubscribe=One-Click", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200, r.text
    s = su.execute("SELECT reason, scope FROM ccm.suppressions WHERE org_id = %s", (A,)).fetchall()
    assert s == [{"reason": "unsubscribed", "scope": "marketing"}]
    k = su.execute("SELECT status, method FROM ccm.consents WHERE contact_id = %s ORDER BY at DESC LIMIT 1", (cid,)).fetchone()
    assert k == {"status": "withdrawn", "method": "unsubscribe"}
    r2 = pub.post(path, content=b"List-Unsubscribe=One-Click", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r2.status_code == 200
    assert su.execute("SELECT count(*) AS n FROM ccm.consents WHERE contact_id = %s", (cid,)).fetchone()["n"] == 2
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s", (A,)).fetchone()["n"] == 1
    det = audit_details(su, A, "contact.unsubscribed")
    assert len(det) == 1 and "@" not in det[0]
    assert "u***@a.test" in pub.get(path).text                                 # Seite zeigt „abgemeldet“

    # One-Click als multipart (manche Mailanbieter) und Adresse ohne Kontakt, Scope all
    p2 = urlparse(unsub.url(A, "stranger@a.test", "all")).path
    assert pub.post(p2, files={"List-Unsubscribe": (None, "One-Click")}).status_code == 200
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s AND scope = 'all' AND email_hash = ccm.email_hash(%s,'stranger@a.test')",
                      (A, A)).fetchone()["n"] == 1
    # gelöschter Kontakt
    gone = contact(su, A, "gone@a.test")
    p3 = urlparse(unsub.url(A, "gone@a.test", "marketing")).path
    su.execute("DELETE FROM ccm.contacts WHERE contact_id = %s", (gone,))
    assert pub.post(p3, data={"lang": "en"}).status_code == 200
    with connect("ccm_worker") as w:
        assert w.execute("SELECT count(*) AS n FROM ccm.marketing_audience(%s,NULL,NULL)", (A,)).fetchone()["n"] == 0


# ------------------------------------------------------------------ Sperrliste
def test_suppression_management(api, orgs, su):
    a, b = orgs
    A = a["org"]
    ca, cb = api(a), api(b)
    contact(su, A, "known@a.test")
    r = ca.post("/api/suppressions", json={"email": "Known@a.test", "scope": "all"})
    assert r.status_code == 201 and r.json()["created"] is True and r.json()["item"]["email"] == "known@a.test"
    r = ca.post("/api/suppressions", json={"email": "known@a.test", "scope": "all"})
    assert r.status_code == 200 and r.json()["created"] is False
    assert ca.post("/api/suppressions", json={"email": "bad"}).status_code == 422
    assert ca.post("/api/suppressions", json={"email": "x@a.test", "scope": "weekly"}).status_code == 422
    anon = ca.post("/api/suppressions", json={"email": "anon@a.test", "scope": "marketing"}).json()["item"]
    assert anon["email"] is None and len(anon["hash_prefix"]) == 12 and anon["removable"] is True
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event) VALUES (%s, ccm.email_hash(%s,'angry@a.test'), 'complaint', 'all', 'svix_1')",
               (A, A))
    lst = ca.get("/api/suppressions").json()
    assert lst["total"] == 3
    angry = next(i for i in lst["items"] if i["reason"] == "complaint")
    assert angry["removable"] is False and angry["email"] is None and angry["source"] == "provider"
    p1 = ca.get("/api/suppressions?limit=2").json()
    p2 = ca.get("/api/suppressions", params={"limit": 2, "cursor": p1["next_cursor"]}).json()
    assert len(p1["items"]) == 2 and len(p2["items"]) == 1 and p2["next_cursor"] is None
    assert ca.get("/api/suppressions?q=anon@a.test").json()["total"] == 1
    assert ca.get("/api/suppressions?reason=complaint").json()["total"] == 1

    rm = {"ref": angry["ref"], "scope": "all", "confirm": True}
    assert ca.post("/api/suppressions/remove", json=rm).json()["error"] == "suppression_not_removable"
    assert ca.post("/api/suppressions/remove", json={"ref": anon["ref"], "scope": "marketing"}).status_code == 422
    assert cb.post("/api/suppressions/remove", json={"ref": anon["ref"], "scope": "marketing", "confirm": True}).status_code == 404
    assert ca.post("/api/suppressions/remove", json={"ref": anon["ref"], "scope": "marketing", "confirm": True}).json() == {"removed": True}
    assert ca.post("/api/suppressions/remove", json={"email": "known@a.test", "scope": "all", "confirm": True}).status_code == 200
    assert ca.get("/api/suppressions").json()["total"] == 1
    assert cb.get("/api/suppressions").json()["total"] == 0
    with as_app(A) as c:
        assert c.execute("DELETE FROM ccm.suppressions WHERE reason = 'complaint'").rowcount == 0

    data = b"Email;Name\nx1@a.test;A\nx2@a.test;B\nnot-an-email;C\nX1@a.test;D\n"
    r = ca.post("/api/suppressions/import?scope=marketing", files={"file": ("s.csv", data, "text/csv")})
    assert r.status_code == 200, r.text
    assert r.json() == {"added": 2, "already_suppressed": 0, "duplicates_in_file": 1, "invalid": 1}
    assert ca.post("/api/suppressions/import?scope=all", files={"file": ("s.csv", b"name\nx\n", "text/csv")}).json()["error"] == "csv_no_email_column"
    det = audit_details(su, A, "suppression.imported") + audit_details(su, A, "suppression.added") + audit_details(su, A, "suppression.removed")
    assert det and all("@" not in d for d in det)


# ------------------------------------------------------------------ Aktivität, Auskunft, Vergessen
def test_activity_data_export_and_forget(api, orgs, su):
    a, b = orgs
    A = a["org"]
    ca, cb = api(a), api(b)
    cid = contact(su, A, "del@a.test")
    grant(su, A, cid)
    gid = ca.post("/api/contact-groups", json={"name": "Members"}).json()["group_id"]
    ca.post(f"/api/contact-groups/{gid}/members", json={"contact_ids": [str(cid)]})
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, subject, state, to_addrs)
                        VALUES (%s,%s,'conversation','regular','Hello Lan','sent',%s) RETURNING message_id""",
                     (A, a["user"], json.dumps([{"email": "Del@a.test", "name": "Lan"}, {"email": "keep@a.test"}]))).fetchone()["message_id"]
    jid = su.execute("INSERT INTO ccm.send_jobs(org_id, message_id, kind, status) VALUES (%s,%s,'conversation','sent') RETURNING job_id",
                     (A, mid)).fetchone()["job_id"]
    for e, k in (("del@a.test", cid), ("keep@a.test", None)):
        su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, name, role, contact_id, status)
                      VALUES (%s,%s,%s,%s,%s,'Lan','to',%s,'delivered')""", (A, mid, jid, e, e, k))
    su.execute("""INSERT INTO ccm.inbound_messages(org_id, provider_email_id, from_email, from_name, subject, received_at)
                  VALUES (%s,'pe-1','del@a.test','Lan','Re: Hello', now())""", (A,))

    act = ca.get(f"/api/contacts/{cid}/activity").json()
    assert act["messages"]["items"][0]["status"] == "delivered" and act["messages"]["items"][0]["subject"] == "Hello Lan"
    assert act["stats"]["total"] == 1 and len(act["inbound"]) == 1 and act["groups"][0]["name"] == "Members"
    assert act["consent"]["current"]["status"] == "granted" and act["contact"]["email"] == "del@a.test"
    assert cb.get(f"/api/contacts/{cid}/activity").status_code == 404

    ex = ca.get(f"/api/contacts/{cid}/data-export")
    assert ex.status_code == 200 and "attachment" in ex.headers["content-disposition"]
    d = ex.json()
    assert d["contact"]["email"] == "del@a.test" and len(d["consents"]) == 1 and d["groups"][0]["name"] == "Members"
    assert len(d["messages_received"]) == 1 and len(d["emails_sent_by_contact"]) == 1 and d["controller"]["org_id"] == A
    assert cb.get(f"/api/contacts/{cid}/data-export").status_code == 404
    assert audit_details(su, A, "contact.data_exported")

    assert ca.post(f"/api/contacts/{cid}/forget", json={"confirm_email": "x@a.test"}).status_code == 422
    assert ca.post(f"/api/contacts/{cid}/forget", json={}).status_code == 422
    assert ca.post(f"/api/contacts/{cid}/forget", json={"confirm_email": "del@a.test", "suppress": "yes"}).status_code == 422
    assert cb.post(f"/api/contacts/{cid}/forget", json={"confirm_email": "del@a.test"}).status_code == 404
    r = ca.post(f"/api/contacts/{cid}/forget", json={"confirm_email": " DEL@a.test", "suppress": True})
    assert r.status_code == 200, r.text
    an = r.json()["anonymised"]
    assert an["message_recipients"] == 1 and an["inbound_messages"] == 1 and an["messages"] == 1
    assert ca.get(f"/api/contacts/{cid}").status_code == 404
    rows = su.execute("SELECT email, email_norm, name, contact_id FROM ccm.message_recipients WHERE message_id = %s ORDER BY email", (mid,)).fetchall()
    gone = next(x for x in rows if x["email"] == "deleted@invalid")
    assert gone["email_norm"].startswith("deleted-") and gone["name"] is None and gone["contact_id"] is None
    assert any(x["email"] == "keep@a.test" for x in rows)
    assert su.execute("SELECT from_email, from_name FROM ccm.inbound_messages WHERE org_id = %s", (A,)).fetchone() == \
        {"from_email": "deleted@invalid", "from_name": None}
    to = su.execute("SELECT to_addrs FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()["to_addrs"]
    assert to[0] == {"email": "deleted@invalid"} and to[1] == {"email": "keep@a.test"}
    assert su.execute("SELECT count(*) AS n FROM ccm.consents WHERE contact_id = %s", (cid,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.contact_group_members WHERE contact_id = %s", (cid,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s AND email_hash = ccm.email_hash(%s,'del@a.test')",
                      (A, A)).fetchone()["n"] == 1
    all_audit = " ".join(x["d"] for x in su.execute("SELECT details::text AS d FROM ccm.audit WHERE org_id = %s", (A,)).fetchall())
    assert "del@a.test" not in all_audit and audit_details(su, A, "contact.forgotten")


# ------------------------------------------------------------------ RLS und Rechte der neuen Tabellen
def test_new_tables_rls_and_grants(su, orgs):
    a, b = orgs
    bc = contact(su, b["org"], "t@b.test")
    su.execute("INSERT INTO ccm.system_mails(org_id, to_email, kind) VALUES (%s,'t@b.test','doi_confirm')", (b["org"],))
    su.execute("""INSERT INTO ccm.consent_tokens(token_hash, org_id, contact_id, mail_id, text_version)
                  VALUES (%s,%s,%s,%s,'v1')""", (uuid.uuid4().bytes, b["org"], bc, uuid.uuid4()))
    with as_app(a["org"]) as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.system_mails").fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM ccm.consent_tokens").fetchone()["n"] == 0
    with as_app(None) as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.system_mails").fetchone()["n"] == 0
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("INSERT INTO ccm.system_mails(org_id, to_email, kind) VALUES (%s,'x@b.test','doi_confirm')", (b["org"],))
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE ccm.system_mails SET status = 'sent'")
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM ccm.claim_system_mails(1, '1 minute')")
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="forbidden"):
        c.execute("SELECT ccm.forget_contact(%s,%s,NULL,NULL)", (b["org"], bc))
    with connect("ccm_worker") as w, pytest.raises(psycopg.errors.InsufficientPrivilege):
        w.execute("INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method) VALUES (%s,%s,'marketing','granted','form')",
                  (b["org"], bc))
    with connect("ccm_worker") as w, pytest.raises(psycopg.errors.InsufficientPrivilege):
        w.execute("SELECT ccm.unsubscribe_apply(%s,'t@b.test','all',NULL)", (b["org"],))
