"""Strang Recht – Betroffenenrechte (r_privacy.py, 199_legal.sql): Anfragen mit Frist, Ausführung über die bestehenden
Endpunkte (Export/Berichtigung/Vergessen/Widerspruch), Einschränkung, Lücken im Export, minimierter Einwilligungsnachweis,
strukturierte manuelle Einwilligung (ohne DOI), Mustertexte, Aufbewahrungsbericht, KI-Hinweise."""
from __future__ import annotations

import hashlib
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from .conftest import connect, contact, make_org
from .e2e_helpers import member


def org(su):
    return make_org(su, f"pr-{uuid.uuid4().hex[:8]}")


def h(o: str, e: str) -> bytes:
    return hashlib.sha256(f"{o}:{e}".encode()).digest()


@contextmanager
def worker_cursor():
    with connect("ccm_worker") as conn, conn.cursor() as cur:
        yield cur


def test_dsr_access_rectification_deadline(su, api):
    a, b = org(su), org(su)
    ca, cb, viewer = api(a), api(b), member(su, a, "viewer")
    cid = contact(su, a["org"], "anna@a.test")
    su.execute("UPDATE ccm.contacts SET phone = '+49 30 1', position = 'Kassenwart' WHERE contact_id = %s", (cid,))
    su.execute("INSERT INTO ccm.contact_notes(org_id, contact_id, body, author_user) SELECT %s, %s, 'Rückruf', user_id FROM ccm.memberships "
               "WHERE org_id = %s LIMIT 1", (a["org"], cid, a["org"]))
    assert viewer.post("/api/privacy/requests", json={"kind": "access", "email": "anna@a.test"}).status_code == 403
    assert ca.post("/api/privacy/requests", json={"kind": "wild", "email": "x"}).status_code == 422
    assert ca.post("/api/privacy/requests", json={"kind": "access", "email": "anna@a.test", "jurisdiction": "mars"}).status_code == 422
    rec = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    r = ca.post("/api/privacy/requests", json={"kind": "access", "email": " Anna@A.test ", "received_at": rec, "jurisdiction": "vn"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["contact_id"] == str(cid) and d["status"] == "open" and d["has_subject"] and "subject_email" not in d
    assert datetime.fromisoformat(d["due_at"]) - datetime.fromisoformat(d["received_at"]) == timedelta(days=30)
    # Adresse nur verschlüsselt + Hash; Audit ohne Adresse
    row = su.execute("SELECT subject_hash, subject_enc FROM ccm.dsr_requests WHERE dsr_id = %s", (d["dsr_id"],)).fetchone()
    assert bytes(row["subject_hash"]) == h(a["org"], "anna@a.test") and b"anna" not in bytes(row["subject_enc"])
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND details::text ILIKE '%%anna@%%'",
                      (a["org"],)).fetchone()["n"] == 0
    assert ca.get(f"/api/privacy/requests/{d['dsr_id']}").json()["subject_email"] == "anna@a.test"
    assert cb.get(f"/api/privacy/requests/{d['dsr_id']}").status_code == 404           # Mandantentrennung
    assert cb.get("/api/privacy/requests").json()["items"] == []
    assert [x["dsr_id"] for x in ca.get("/api/privacy/requests?status=open").json()["items"]] == [d["dsr_id"]]
    assert ca.get("/api/privacy/requests?status=wild").status_code == 422
    # Auskunft = bestehender Export, ergänzt um bisher fehlende Bereiche
    r = ca.post(f"/api/privacy/requests/{d['dsr_id']}/execute", json={})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    ex = r.json()
    assert ex["contact_extra"]["phone"] == "+49 30 1" and ex["contact_extra"]["position"] == "Kassenwart"
    assert ex["notes"][0]["body"] == "Rückruf" and ex["data_subject_requests"][0]["kind"] == "access"
    for k in ("form_signups", "automation_runs", "event_invitations", "poll_answers", "tracking_events", "segments", "mail_lists"):
        assert k in ex
    st = ca.get(f"/api/privacy/requests/{d['dsr_id']}").json()
    assert st["status"] == "in_progress" and st["evidence"][0]["action"] == "data_export"
    # Berichtigung über PATCH /api/contacts/{id}
    r2 = ca.post("/api/privacy/requests", json={"kind": "rectification", "email": "anna@a.test"}).json()
    x = f"/api/privacy/requests/{r2['dsr_id']}/execute"
    assert ca.post(x, json={}).status_code == 422
    r = ca.post(x, json={"changes": {"first_name": "Anna-Lena"}})
    assert r.status_code == 200 and r.json()["action"] == "rectified"
    assert su.execute("SELECT first_name FROM ccm.contacts WHERE contact_id = %s", (cid,)).fetchone()["first_name"] == "Anna-Lena"
    # Abschluss, danach fest
    p = f"/api/privacy/requests/{d['dsr_id']}"
    assert ca.patch(p, json={"status": "wild"}).status_code == 422
    assert ca.patch(p, json={"contact_id": str(uuid.uuid4())}).status_code == 422
    r = ca.patch(p, json={"status": "completed", "note": "per Post versandt"})
    assert r.status_code == 200 and r.json()["completed_at"] and r.json()["overdue"] is False
    assert ca.patch(p, json={"note": "x"}).status_code == 409
    assert ca.post(f"{p}/execute", json={}).status_code == 409
    # Anfrage ohne bekannten Kontakt: Auskunft nicht ausführbar
    r3 = ca.post("/api/privacy/requests", json={"kind": "access", "email": "fremd@a.test"}).json()
    assert r3["contact_id"] is None
    assert ca.post(f"/api/privacy/requests/{r3['dsr_id']}/execute", json={}).status_code == 409


def test_dsr_worker_deadline_warning(su, api, monkeypatch):
    from ccm import w_legal
    a = org(su)
    ca = api(a)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    d = ca.post("/api/privacy/requests", json={"kind": "objection", "email": "alt@a.test", "received_at": old}).json()
    assert d["overdue"] is True
    near = (datetime.now(timezone.utc) - timedelta(days=26)).isoformat()
    n = ca.post("/api/privacy/requests", json={"kind": "objection", "email": "bald@a.test", "received_at": near}).json()
    with monkeypatch.context() as m:
        m.setattr(w_legal.db, "system", worker_cursor)
        w_legal.legal_round(force=True)
    rows = {r["dsr_id"]: r for r in su.execute("SELECT dsr_id::text, warned_at, overdue_flagged_at FROM ccm.dsr_requests "
                                                 "WHERE dsr_id IN (%s,%s)", (d["dsr_id"], n["dsr_id"])).fetchall()}
    assert rows[d["dsr_id"]]["overdue_flagged_at"] and rows[n["dsr_id"]]["warned_at"] and not rows[n["dsr_id"]]["overdue_flagged_at"]
    ev = su.execute("SELECT code FROM ccm.ops_events WHERE org_id = %s", (a["org"],)).fetchall()
    assert {"dsr_overdue", "dsr_due_soon"} <= {e["code"] for e in ev}
    # Betreiberübersicht zeigt die überfällige Anfrage (ohne Adresse)
    adm = make_org(su, f"pop-{uuid.uuid4().hex[:6]}")
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (adm["user"],)).fetchone()
    su.execute("INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by) VALUES (%s,%s,'P','operator_readonly','t')",
               (u["identity_issuer"], u["identity_subject"]))
    op = api(adm, "viewer")
    su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (adm["user"],))
    r = op.get("/api/admin/legal/dsr")
    mine = [i for i in r.json()["orgs"] if i["org_id"] == a["org"]]
    assert mine and mine[0]["overdue"] == 1 and mine[0]["open"] == 2 and "@" not in r.text


def test_dsr_erasure_objection_restriction(su, api):
    a = org(su)
    ca, sender = api(a), member(su, a, "sender")
    cid = contact(su, a["org"], "weg@a.test")
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version, evidence)
                  VALUES (%s,%s,'marketing','granted', now() - interval '1 day','double_opt_in','v1','{"source":"form"}')""",
               (a["org"], cid))
    ev = su.execute("""INSERT INTO ccm.events(org_id, title, starts_at, ends_at, created_by)
                       SELECT %s, 'Fest', now() + interval '3 days', now() + interval '3 days 2 hours', user_id
                         FROM ccm.memberships WHERE org_id = %s LIMIT 1 RETURNING event_id""", (a["org"], a["org"])).fetchone()["event_id"]
    su.execute("INSERT INTO ccm.event_invitees(org_id, event_id, email_norm, token_hash) VALUES (%s,%s,'weg@a.test',%s)",
               (a["org"], ev, hashlib.sha256(uuid.uuid4().bytes).digest()))
    d = ca.post("/api/privacy/requests", json={"kind": "erasure", "email": "weg@a.test"}).json()
    x = f"/api/privacy/requests/{d['dsr_id']}/execute"
    assert sender.post(x, json={"confirm_email": "weg@a.test"}).status_code == 403
    assert ca.post(x, json={"confirm_email": "anders@a.test"}).status_code == 422
    r = ca.post(x, json={"confirm_email": "weg@a.test"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["extras"]["event_invitees"] == 1
    assert su.execute("SELECT count(*) AS n FROM ccm.contacts WHERE contact_id = %s", (cid,)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.event_invitees WHERE email_norm = 'weg@a.test'").fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s AND email_hash = %s",
                      (a["org"], h(a["org"], "weg@a.test"))).fetchone()["n"] >= 1
    # T6: minimierter Einwilligungsnachweis bleibt (Hash, Zeitpunkt, Methode, Textversion), keine Adresse
    arc = su.execute("SELECT * FROM ccm.consent_evidence_archive WHERE org_id = %s", (a["org"],)).fetchall()
    assert len(arc) == 1 and bytes(arc[0]["email_hash"]) == h(a["org"], "weg@a.test")
    assert arc[0]["method"] == "double_opt_in" and arc[0]["text_version"] == "v1" and arc[0]["source"] == "form"
    assert "weg@" not in str(arc[0])
    # Löschung des Nachweises erst nach mindestens 1 Jahr (Worker)
    su.execute("UPDATE ccm.consent_evidence_archive SET archived_at = now() - interval '200 days' WHERE org_id = %s", (a["org"],))
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.legal_worker_round()")
    assert su.execute("SELECT count(*) AS n FROM ccm.consent_evidence_archive WHERE org_id = %s", (a["org"],)).fetchone()["n"] == 1
    su.execute("UPDATE ccm.consent_evidence_archive SET archived_at = now() - interval '400 days' WHERE org_id = %s", (a["org"],))
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.legal_worker_round()")
    assert su.execute("SELECT count(*) AS n FROM ccm.consent_evidence_archive WHERE org_id = %s", (a["org"],)).fetchone()["n"] == 0

    # Widerspruch: Einwilligung widerrufen, Marketing gesperrt, Messung abgelehnt
    k2 = contact(su, a["org"], "nein@a.test")
    o = ca.post("/api/privacy/requests", json={"kind": "objection", "email": "nein@a.test"}).json()
    r = ca.post(f"/api/privacy/requests/{o['dsr_id']}/execute", json={})
    assert r.status_code == 200 and r.json()["result"]["marketing_suppressed"] and r.json()["result"]["tracking_opted_out"]
    assert su.execute("SELECT count(*) AS n FROM ccm.tracking_optouts WHERE org_id = %s AND email_hash = %s",
                      (a["org"], h(a["org"], "nein@a.test"))).fetchone()["n"] == 1
    # Einschränkung: Sperre (nicht über Sperrliste aufhebbar), Automation übersprungen, Aufhebung möglich
    k3 = contact(su, a["org"], "halt@a.test")
    rs = ca.post("/api/privacy/requests", json={"kind": "restriction", "email": "halt@a.test"}).json()
    x = f"/api/privacy/requests/{rs['dsr_id']}/execute"
    assert ca.post(x, json={"lift": "ja"}).status_code == 422
    r = ca.post(x, json={})
    assert r.status_code == 200 and r.json()["result"]["restricted"] is True and r.json()["result"]["sending_blocked"]
    assert su.execute("SELECT processing_restricted FROM ccm.contacts WHERE contact_id = %s", (k3,)).fetchone()["processing_restricted"]
    r = ca.post("/api/suppressions/remove", json={"email": "halt@a.test", "scope": "all", "confirm": True})
    assert r.status_code == 409 and r.json()["error"] == "suppression_not_removable"
    assert su.execute("SELECT ccm.privacy_ai_blocked(%s, ARRAY['HALT@a.test']) AS b", (a["org"],)).fetchone()["b"] is True
    r = ca.post(x, json={"lift": True})
    assert r.status_code == 200 and r.json()["action"] == "restriction_lifted"
    assert not su.execute("SELECT processing_restricted FROM ccm.contacts WHERE contact_id = %s", (k3,)).fetchone()["processing_restricted"]
    del k2


def test_structured_consent_templates_stats(su, api):
    a = org(su)
    ca, viewer = api(a), member(su, a, "viewer")
    cid = contact(su, a["org"], "papier@a.test")
    t = ca.get("/api/privacy/consent-templates").json()
    assert t["version"] and t["review_required"] is True
    assert {(i["purpose"], i["locale"]) for i in t["items"]} == {(p, l) for p in ("marketing", "tracking") for l in ("de", "en", "vi")}
    ev = {"source": "Papierformular Infostand", "date": "2026-12-01T10:00:00Z", "text_version": t["version"],
          "evidence_hash": hashlib.sha256(b"scan").hexdigest()}
    assert viewer.post("/api/privacy/consents", json={"contact_id": str(cid), "evidence": ev}).status_code == 403
    r = ca.post("/api/privacy/consents", json={"contact_id": str(cid), "evidence": {**ev, "evidence_hash": None}})
    assert r.status_code == 422 and "evidence.evidence_hash" in r.json()["details"]["fields"]
    assert ca.post("/api/privacy/consents", json={"contact_id": str(cid)}).status_code == 422
    assert ca.post("/api/privacy/consents", json={"contact_id": str(uuid.uuid4()), "evidence": ev}).status_code == 404
    r = ca.post("/api/privacy/consents", json={"contact_id": str(cid), "purpose": "tracking", "evidence": ev})
    assert r.status_code == 201 and r.json()["without_doi"] is True and r.json()["purpose"] == "tracking"
    r = ca.post("/api/privacy/consents", json={"contact_id": str(cid), "evidence": ev, "note": "Infostand Sommerfest"})
    assert r.status_code == 201 and r.json()["method"] == "form"
    k = su.execute("SELECT evidence FROM ccm.consents WHERE consent_id = %s", (r.json()["consent_id"],)).fetchone()["evidence"]
    assert k["structured"] and k["without_doi"] and k["source"] == "Papierformular Infostand"
    s = ca.get("/api/privacy/consent-stats").json()
    assert s["granted_without_doi"] == 2 and s["granted_with_doi"] == 0
    # Manuelle Einwilligung hebt keine Abmeldung auf
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event) VALUES (%s,%s,'unsubscribed','marketing','manual')",
               (a["org"], h(a["org"], "papier@a.test")))
    r = ca.post("/api/privacy/consents", json={"contact_id": str(cid), "evidence": ev})
    assert r.status_code == 409 and r.json()["error"] == "requires_double_opt_in"
    r = ca.post("/api/privacy/consents", json={"contact_id": str(cid), "status": "withdrawn",
                                               "evidence": {**ev, "evidence_hash": None}})
    assert r.status_code == 201 and r.json()["without_doi"] is False
    # Einwilligungstexte festhalten (unveränderlich)
    body = {"purpose": "marketing", "version": t["version"], "locale": "de", "text": t["items"][0]["text"]}
    assert ca.post("/api/privacy/consent-texts", json=body).status_code == 201
    assert ca.post("/api/privacy/consent-texts", json=body).status_code == 200
    assert ca.post("/api/privacy/consent-texts", json={**body, "text": "Anderer Wortlaut, gleiche Version"}).status_code == 409
    assert ca.post("/api/privacy/consent-texts", json={**body, "locale": "fr"}).status_code == 422
    assert ca.get("/api/privacy/consent-texts").json()["items"][0]["version"] == t["version"]
    with pytest.raises(psycopg.Error):
        su.execute("DELETE FROM ccm.consent_text_versions WHERE org_id = %s", (a["org"],))


def test_retention_report_and_ai_notice(su, api, monkeypatch):
    a = org(su)
    ca = api(a)
    su.execute("INSERT INTO ccm.org_security(org_id, audit_retention_days) VALUES (%s, 730) "
               "ON CONFLICT (org_id) DO UPDATE SET audit_retention_days = 730", (a["org"],))
    r = ca.get("/api/privacy/retention")
    assert r.status_code == 200
    d = r.json()
    kinds = {i["data_kind"]: i for i in d["items"]}
    assert {"mail_trash", "tracking_raw", "consent_evidence", "audit", "dsr_subject"} <= set(kinds)
    assert d["settings"]["audit_retention_days"] == 730 and kinds["audit"]["org_value"] == 730
    assert member(su, a, "sender").get("/api/privacy/retention").status_code == 403
    monkeypatch.setenv("CCM_AI_ENABLED", "1")
    x = ca.get("/api/ai/data-processing").json()
    assert x["contract_status"] == "unconfirmed" and x["retention_confirmed"] is False and x["notice"]["de"]
    assert x["retention"] == "none"                     # bestehende Felder bleiben
