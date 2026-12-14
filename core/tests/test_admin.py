"""Strang Betreiber-Admin: Zugriff (404 für Nicht-Betreiber, MFA, Rollen), Betreiberaktionen mit Pflichtgrund und Protokoll,
Tarifversionen, Feature-Schalter, Qualitätsrunde (Idempotenz), ops_events, keine Datenpreisgabe an Mandanten."""
from __future__ import annotations

import hashlib
import inspect
import secrets
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, connect, make_org
from .legal_helpers import make_legal_ready


def h(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


@pytest.fixture(autouse=True)
def _no_mfa_bypass(monkeypatch):
    monkeypatch.delenv("CCM_ADMIN_ALLOW_NO_MFA", raising=False)


def make_operator(su, o: dict, role: str = "operator_admin", name: str = "Op") -> uuid.UUID:
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()
    return su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                         VALUES (%s,%s,%s,%s,'test') RETURNING operator_id""",
                      (u["identity_issuer"], u["identity_subject"], name, role)).fetchone()["operator_id"]


@pytest.fixture()
def opc(su, api):
    """opc(role='operator_admin', mfa=True) -> (TestClient eines Betreibers mit eigener Heimat-Organisation, org-dict)"""
    def make(role: str = "operator_admin", mfa: bool = True, home: dict | None = None):
        o = home or make_org(su, f"ops-{uuid.uuid4().hex[:6]}")
        c = api(o, "viewer")
        make_operator(su, o, role, f"Op {role}")
        su.execute("UPDATE ccm.sessions SET mfa = %s WHERE user_id = %s", (mfa, o["user"]))
        return c, o
    return make


REASON = "Ticket 4711: Prüfung durch Betrieb"


# ------------------------------------------------------------------ Zugriff
def test_non_operator_gets_404(su, orgs, api):
    a, b = orgs
    tenant = api(a, "owner")
    for path in ("/api/admin/me", "/api/admin/orgs", f"/api/admin/orgs/{b['org']}", "/api/admin/plans", "/api/admin/quality",
                 "/api/admin/errors", "/api/admin/abuse", "/api/admin/domains", "/api/admin/usage", "/api/admin/audit"):
        r = tenant.get(path)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, path
    r = tenant.post(f"/api/admin/orgs/{b['org']}/pause", json={"reason": REASON})
    assert r.status_code == 404
    assert su.execute("SELECT status FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()["status"] == "active"
    # ohne Sitzung ebenfalls 404
    from fastapi.testclient import TestClient
    from ccm import app as A
    anon = TestClient(A.app, base_url="https://testserver")
    assert anon.get("/api/admin/me").status_code == 404
    anon.close()
    # deaktivierter Betreiber: 404
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, active)
                  SELECT identity_issuer, identity_subject, 'Alt', 'operator_admin', false FROM ccm.users WHERE user_id = %s""",
               (a["user"],))
    su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (a["user"],))
    assert tenant.get("/api/admin/me").status_code == 404


def test_mfa_required(su, orgs, opc, monkeypatch):
    c, _ = opc("operator_admin", mfa=False)
    r = c.get("/api/admin/me")
    assert r.status_code == 403 and r.json()["error"] == "mfa_required"
    assert c.get("/api/admin/orgs").json()["error"] == "mfa_required"
    monkeypatch.setenv("CCM_ADMIN_ALLOW_NO_MFA", "1")
    r = c.get("/api/admin/me")
    assert r.status_code == 200 and r.json()["mfa"] is False and r.json()["can_write"] is True


def test_session_set_mfa_from_amr(su, orgs):
    a, _ = orgs
    toks = {k: secrets.token_urlsafe(32) for k in ("pwd", "otp", "passkey", "old")}
    for k, t in toks.items():
        su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
                   (h(t), a["user"], a["org"]))
    su.execute("UPDATE ccm.sessions SET created_at = now() - interval '10 minutes' WHERE token_hash = %s", (h(toks["old"]),))
    with connect("ccm_app") as c:
        q = "SELECT ccm.session_set_mfa(%s, %s) AS r"
        assert c.execute(q, (h(toks["pwd"]), ["pwd"])).fetchone()["r"] is False
        assert c.execute(q, (h(toks["otp"]), ["pwd", "otp"])).fetchone()["r"] is True
        assert c.execute(q, (h(toks["passkey"]), ["user", "hwk"])).fetchone()["r"] is True
        assert c.execute(q, (h(toks["old"]), ["mfa"])).fetchone()["r"] is False      # nur direkt nach der Anmeldung
    got = {r["token_hash"]: r["mfa"] for r in su.execute("SELECT token_hash, mfa FROM ccm.sessions WHERE user_id = %s", (a["user"],))}
    assert got[h(toks["pwd"])] is False and got[h(toks["otp"])] is True and got[h(toks["passkey"])] is True
    assert got[h(toks["old"])] is False


def test_roles_readonly_and_support(su, orgs, opc):
    a, b = orgs
    ro, _ = opc("operator_readonly")
    assert ro.get("/api/admin/me").json()["can_write"] is False
    assert ro.get("/api/admin/orgs", params={"q": a["org"]}).status_code == 200
    d = ro.get(f"/api/admin/orgs/{a['org']}").json()
    assert d["members"] is None and d["members_by_role"] == {"owner": 1}
    for method, path, body in (("post", f"/api/admin/orgs/{b['org']}/pause", {"reason": REASON}),
                               ("put", "/api/admin/plans/pilot", {"reason": REASON, "plan": {"name": "X"}}),
                               ("patch", f"/api/admin/orgs/{b['org']}/limits", {"reason": REASON, "limits": {"contract_daily_cap": 5}})):
        r = getattr(ro, method)(path, json=body)
        assert r.status_code == 403 and r.json()["error"] == "forbidden", path
    sup, _ = opc("operator_support")
    d = sup.get(f"/api/admin/orgs/{a['org']}").json()
    assert d["members"][0]["role"] == "owner" and "email" in d["members"][0]
    assert sup.post(f"/api/admin/orgs/{b['org']}/pause", json={"reason": REASON}).status_code == 403
    assert su.execute("SELECT status FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()["status"] == "active"
    # auch direkt in der Datenbank: readonly darf keine Aktion ausführen
    tok = secrets.token_urlsafe(32)
    o = make_org(su, f"ro-{uuid.uuid4().hex[:6]}")
    make_operator(su, o, "operator_readonly")
    su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at, mfa) VALUES (%s,%s,%s, now() + interval '1 hour', true)",
               (h(tok), o["user"], o["org"]))
    with connect("ccm_app") as c, pytest.raises(psycopg.Error, match="ccm:forbidden"):
        c.execute("SELECT ccm.admin_org_action(%s,%s,'pause','{}'::jsonb,%s,NULL)", (h(tok), b["org"], REASON))


# ------------------------------------------------------------------ Aktionen
def test_pause_resume_audit_and_tenant_view(su, orgs, opc, api):
    a, b = orgs
    c, _ = opc()
    r = c.post(f"/api/admin/orgs/{b['org']}/pause", json={})
    assert r.status_code == 422 and r.json()["details"]["fields"]["reason"] == "required"
    r = c.post(f"/api/admin/orgs/{b['org']}/pause", json={"reason": "kurz"})
    assert r.status_code == 422                                   # unter 5 Zeichen
    r = c.post(f"/api/admin/orgs/{b['org']}/pause", json={"reason": REASON})
    assert r.status_code == 200, r.text
    assert r.json()["org"]["paused"] is True and r.json()["org"]["paused_reason"] == "operator"
    row = su.execute("""SELECT o.status, l.paused_reason FROM ccm.orgs o JOIN ccm.org_limits l USING (org_id)
                         WHERE org_id = %s""", (b["org"],)).fetchone()
    assert row == {"status": "paused", "paused_reason": "operator"}
    # Betreiberprotokoll (org_id NULL, mit Grund) und Protokoll der Organisation (ohne Grund, ohne Namen)
    op_entry = su.execute("""SELECT * FROM ccm.audit WHERE action = 'admin.org.pause' AND details->>'org' = %s
                              ORDER BY id DESC LIMIT 1""", (b["org"],)).fetchone()
    assert op_entry["org_id"] is None and op_entry["actor_label"].startswith("operator:")
    assert op_entry["details"]["reason"] == REASON and op_entry["details"]["operator_role"] == "operator_admin"
    t_entry = su.execute("SELECT * FROM ccm.audit WHERE org_id = %s AND action = 'org.pause'", (b["org"],)).fetchone()
    assert t_entry["actor_label"] == "operator" and "reason" not in t_entry["details"]
    tenant = api(b, "owner")
    t = tenant.get("/api/org/audit")
    assert t.status_code == 200 and REASON not in t.text and "Op operator_admin" not in t.text
    assert any(i["action"] == "org.pause" for i in t.json()["items"])
    # Lesen wird protokolliert; Detail zeigt die Aktion
    d = c.get(f"/api/admin/orgs/{b['org']}").json()
    assert any(x["action"] == "admin.org.pause" and x["reason"] == REASON for x in d["operator_actions"])
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE action = 'admin.view.org' AND details->>'org' = %s",
                      (b["org"],)).fetchone()["n"] >= 1
    # Filter: pausiert
    ids = [o["org_id"] for o in c.get("/api/admin/orgs", params={"paused": "true", "limit": 200}).json()["items"]]
    assert b["org"] in ids and a["org"] not in ids
    # Notbremse zusätzlich gesetzt -> Fortsetzen hebt beides auf
    su.execute("UPDATE ccm.org_limits SET paused_reason = 'complaint_rate' WHERE org_id = %s", (b["org"],))
    r = c.post(f"/api/admin/orgs/{b['org']}/resume", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["result"]["cleared_paused_reason"] == "complaint_rate"
    row = su.execute("""SELECT o.status, l.paused_reason FROM ccm.orgs o JOIN ccm.org_limits l USING (org_id)
                         WHERE org_id = %s""", (b["org"],)).fetchone()
    assert row == {"status": "active", "paused_reason": None}
    assert c.post("/api/admin/orgs/nicht-da/pause", json={"reason": REASON}).status_code == 404


def test_sending_mode_marketing_warmup_limits(su, orgs, opc):
    a, b = orgs
    c, _ = opc()
    base = f"/api/admin/orgs/{b['org']}"
    make_legal_ready(su, b)          # 199: Gate legal_ready zusätzlich zu den bisherigen Bedingungen
    r = c.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "live", "approved_by": "Stefan"})
    assert r.status_code == 409 and r.json()["error"] == "confirm_mismatch" and r.json()["details"]["expected"] == f"LIVE {b['org']}"
    r = c.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "live", "confirm": f"LIVE {b['org']}"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["approved_by"] == "required"
    r = c.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "live", "confirm": f"LIVE {b['org']}", "approved_by": "Stefan"})
    assert r.status_code == 200, r.text
    o = su.execute("SELECT sending_mode, live_approved_by FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()
    assert o == {"sending_mode": "live", "live_approved_by": "Stefan"}
    assert c.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "internal_only"}).status_code == 200
    assert c.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "wild"}).status_code == 422
    # Marketing
    r = c.post(f"{base}/marketing", json={"reason": REASON, "enabled": True, "approved_by": "Stefan"})
    assert r.status_code == 409
    r = c.post(f"{base}/marketing", json={"reason": REASON, "enabled": True, "approved_by": "Stefan", "confirm": f"MARKETING {b['org']}"})
    assert r.status_code == 200
    assert su.execute("SELECT marketing_enabled, marketing_approved_by FROM ccm.orgs WHERE org_id = %s",
                      (b["org"],)).fetchone() == {"marketing_enabled": True, "marketing_approved_by": "Stefan"}
    assert c.post(f"{base}/marketing", json={"reason": REASON}).status_code == 422          # enabled fehlt: nichts abschalten
    assert su.execute("SELECT marketing_enabled FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()["marketing_enabled"]
    assert c.post(f"{base}/marketing", json={"reason": REASON, "enabled": False}).status_code == 200
    assert not su.execute("SELECT marketing_enabled FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()["marketing_enabled"]
    # Aufwärmstufe
    assert c.post(f"{base}/warmup", json={"reason": REASON, "stage": 99}).status_code == 422
    assert c.post(f"{base}/warmup", json={"reason": REASON, "stage": 3}).status_code == 200
    assert su.execute("SELECT warmup_stage FROM ccm.org_limits WHERE org_id = %s", (b["org"],)).fetchone()["warmup_stage"] == 3
    # Limits: Vertrag und Monatsgrenze wirken in effective_limits
    r = c.patch(f"{base}/limits", json={"reason": REASON, "limits": {"contract_daily_cap": 100, "monthly_cap_override": 1234}})
    assert r.status_code == 200, r.text
    lim = su.execute("SELECT * FROM ccm.effective_limits(%s)", (b["org"],)).fetchone()
    assert lim["daily_cap"] == 100 and lim["monthly_cap"] == 1234
    assert c.patch(f"{base}/limits", json={"reason": REASON, "limits": {"bogus": 1}}).status_code == 422
    assert c.patch(f"{base}/limits", json={"reason": REASON, "limits": {"max_conversation_recipients": 500}}).status_code == 422
    assert c.patch(f"{base}/limits", json={"reason": REASON, "limits": {"monthly_cap_override": None}}).status_code == 200
    assert su.execute("SELECT monthly_cap FROM ccm.effective_limits(%s)", (b["org"],)).fetchone()["monthly_cap"] == 20000


def test_revoke_sessions_keeps_own(su, orgs, opc, api):
    a, b = orgs
    tenant = api(b, "owner")
    assert tenant.get("/api/me").status_code == 200
    c, _ = opc(home=b)                         # Betreiber mit Sitzung in derselben Organisation
    r = c.post(f"/api/admin/orgs/{b['org']}/revoke-sessions", json={"reason": REASON, "confirm": "falsch"})
    assert r.status_code == 409
    r = c.post(f"/api/admin/orgs/{b['org']}/revoke-sessions", json={"reason": REASON, "confirm": b["org"]})
    assert r.status_code == 200 and r.json()["result"]["sessions_revoked"] >= 1
    assert tenant.get("/api/me").status_code == 401
    assert c.get("/api/admin/me").status_code == 200


# ------------------------------------------------------------------ Tarife und Feature-Schalter
def test_plan_versioning_assignment_and_daily_cap(su, orgs, opc):
    a, b = orgs
    c, _ = opc()
    pid = f"t{uuid.uuid4().hex[:8]}"
    body = {"reason": REASON, "plan": {"name": "Team", "monthly_cap": 5000, "max_members": 10, "features": {"campaigns": True},
                                       "price_ref": "ryhpay:price_123"}}
    r = c.put(f"/api/admin/plans/{pid}", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1 and r.json()["created"] is True
    r = c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"monthly_cap": 6000, "daily_cap": 50}})
    assert r.json()["version"] == 2 and r.json()["changed"] is True
    r = c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"monthly_cap": 6000}})
    assert r.json()["version"] == 2 and r.json()["changed"] is False
    hist = c.get(f"/api/admin/plans/{pid}/history").json()["items"]
    assert [x["version"] for x in hist] == [2, 1] and hist[0]["reason"] == REASON
    assert hist[0]["changed_by"] == "operator:Op operator_admin" and hist[1]["snapshot"]["monthly_cap"] == 5000
    # Änderung über plan.sh (direktes SQL) erzeugt ebenfalls eine Version
    su.execute("UPDATE ccm.plans SET name = 'Team+' WHERE plan_id = %s", (pid,))
    assert su.execute("SELECT version FROM ccm.plans WHERE plan_id = %s", (pid,)).fetchone()["version"] == 3
    assert su.execute("SELECT changed_by FROM ccm.plan_history WHERE plan_id = %s AND version = 3",
                      (pid,)).fetchone()["changed_by"].startswith("sql:")
    # Eingabeprüfung
    bad = c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"features": {"campaigns": "yes"}, "price": 9}})
    assert bad.status_code == 422 and "price" in bad.json()["details"]["fields"]
    bad = c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"features": {"campaigns": "yes"}}})
    assert bad.status_code == 422 and bad.json()["details"]["fields"]["features"] == "invalid"
    assert c.put("/api/admin/plans/neu-ohne-name", json={"reason": REASON, "plan": {"monthly_cap": 1}}).status_code == 422
    # Zuweisung; Tagesgrenze des Tarifs wirkt
    r = c.post(f"/api/admin/orgs/{b['org']}/plan", json={"reason": REASON, "plan_id": pid})
    assert r.status_code == 200 and r.json()["result"]["plan_version"] == 3
    assert su.execute("SELECT plan_id FROM ccm.orgs WHERE org_id = %s", (b["org"],)).fetchone()["plan_id"] == pid
    assert su.execute("SELECT daily_cap FROM ccm.effective_limits(%s)", (b["org"],)).fetchone()["daily_cap"] == 50
    c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"active": False}})
    r = c.post(f"/api/admin/orgs/{a['org']}/plan", json={"reason": REASON, "plan_id": pid})
    assert r.status_code == 422                               # inaktiver Tarif nicht neu zuweisbar
    plans = {p["plan_id"]: p for p in c.get("/api/admin/plans").json()["items"]}
    assert plans[pid]["orgs"] == 1 and plans[pid]["price_ref"] == "ryhpay:price_123" and plans[pid]["active"] is False


def test_org_feature(su, orgs, opc):
    a, b = orgs
    c, _ = opc()
    pid = f"f{uuid.uuid4().hex[:8]}"
    assert c.put(f"/api/admin/plans/{pid}", json={"reason": REASON, "plan": {"name": "Feat", "monthly_cap": 100,
                                                                              "features": {"campaigns": True, "forms": False}}}).status_code == 200
    assert c.post(f"/api/admin/orgs/{b['org']}/plan", json={"reason": REASON, "plan_id": pid}).status_code == 200

    def feat(org_ctx: str, org: str, f: str):
        with connect("ccm_app") as x:
            with x.transaction():
                x.execute("SELECT set_config('ccm.org_id', %s, true)", (org_ctx,))
                return x.execute("SELECT ccm.org_feature(%s, %s) AS r", (org, f)).fetchone()["r"]
    assert feat(b["org"], b["org"], "campaigns") is True
    assert feat(b["org"], b["org"], "forms") is False
    assert feat(b["org"], b["org"], "unknown_feature") is False
    r = c.put(f"/api/admin/orgs/{b['org']}/features/forms", json={"reason": REASON, "enabled": True})
    assert r.status_code == 200 and r.json()["result"]["effective"] is True
    assert feat(b["org"], b["org"], "forms") is True
    c.put(f"/api/admin/orgs/{b['org']}/features/campaigns", json={"reason": REASON, "enabled": False})
    assert feat(b["org"], b["org"], "campaigns") is False
    assert c.put(f"/api/admin/orgs/{b['org']}/features/campaigns", json={"reason": REASON, "enabled": None}).status_code == 200
    assert feat(b["org"], b["org"], "campaigns") is True
    assert c.put(f"/api/admin/orgs/{b['org']}/features/campaigns", json={"reason": REASON, "enabled": "ja"}).status_code == 422
    with pytest.raises(psycopg.Error, match="ccm:forbidden"):
        feat(a["org"], b["org"], "campaigns")               # fremder Mandant
    with connect("ccm_worker") as w:                         # Worker ohne Mandantenkontext
        assert w.execute("SELECT ccm.org_feature(%s, 'forms') AS r", (b["org"],)).fetchone()["r"] is True
        assert w.execute("SELECT ccm.org_features(%s) AS r", (b["org"],)).fetchone()["r"] == {"campaigns": True, "forms": True}


# ------------------------------------------------------------------ Qualität, Fehler, Übersichten
def _send_history(su, org: dict, statuses: list[str]):
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, state, subject)
                        VALUES (%s,%s,'individual','regular',true,'sent','Q') RETURNING message_id""",
                     (org["org"], org["user"])).fetchone()["message_id"]
    for i, st in enumerate(statuses):
        e = f"r{i}-{uuid.uuid4().hex[:6]}@example.test"
        jid = su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, recipient_norm, status, sent_at)
                            VALUES (%s,%s,'individual',%s,%s, now()) RETURNING job_id""",
                         (org["org"], mid, e, "failed" if st == "failed" else "sent")).fetchone()["job_id"]
        su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, status)
                      VALUES (%s,%s,%s,%s,%s,'individual',%s)""", (org["org"], mid, jid, e, e, st))


def _worker_pool():
    from psycopg_pool import ConnectionPool
    return ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)


def test_quality_daily_idempotent_and_alerts(su, orgs, opc):
    from ccm import db, w_admin
    a, b = orgs
    _send_history(su, a, ["delivered", "bounced", "complained", "failed"])
    _send_history(su, b, ["delivered"] * 58 + ["complained", "bounced"])
    pool = _worker_pool()
    old, db._pool = db._pool, pool
    try:
        assert w_admin.quality_round(force=True) >= 2
        q = su.execute("SELECT * FROM ccm.quality_daily WHERE org_id = %s", (a["org"],)).fetchall()
        assert len(q) == 1
        assert {k: q[0][k] for k in ("sent", "delivered", "bounced", "complained", "failed", "suppressed")} == \
            {"sent": 3, "delivered": 1, "bounced": 1, "complained": 1, "failed": 1, "suppressed": 0}
        before = q[0]["updated_at"]
        assert w_admin.quality_round() == 0                       # gedrosselt (stündlich)
        assert w_admin.quality_round(force=True) == 0             # nichts geändert: idempotent
        q2 = su.execute("SELECT * FROM ccm.quality_daily WHERE org_id = %s", (a["org"],)).fetchall()
        assert len(q2) == 1 and q2[0]["updated_at"] == before
        # neuer Status -> genau diese Zeile ändert sich
        su.execute("UPDATE ccm.message_recipients SET status = 'delivered' WHERE org_id = %s AND status = 'failed'", (a["org"],))
        assert w_admin.quality_round(force=True) == 1
        assert su.execute("SELECT delivered, failed FROM ccm.quality_daily WHERE org_id = %s", (a["org"],)).fetchone() == \
            {"delivered": 2, "failed": 0}
    finally:
        db._pool = old
        pool.close()
    # Warnung: b hat 1/60 Beschwerden (> 0,08 %), a unter 50 Mails -> keine
    ev = su.execute("SELECT * FROM ccm.ops_events WHERE org_id = %s AND code = 'complaint_rate_high'", (b["org"],)).fetchone()
    assert ev["level"] == "warn" and ev["component"] == "quality" and ev["count"] >= 2   # dedupliziert je Tag
    assert not su.execute("SELECT 1 FROM ccm.ops_events WHERE org_id = %s", (a["org"],)).fetchall()
    # Konsole
    c, _ = opc()
    ql = c.get("/api/admin/quality", params={"days": 7}).json()
    row = next(x for x in ql["by_org"] if x["org_id"] == b["org"])
    assert row["sent"] == 60 and float(row["complaint_rate"]) == pytest.approx(1 / 60, abs=1e-5)
    assert len(ql["series"]) == 7
    lst = c.get("/api/admin/orgs", params={"q": b["org"]}).json()["items"]
    assert lst[0]["quality"]["sent_7d"] == 60
    errs = c.get("/api/admin/errors", params={"org_id": b["org"]}).json()
    assert any(e["code"] == "complaint_rate_high" for e in errs["items"])
    assert c.get("/api/admin/errors", params={"level": "fatal"}).status_code == 422


def test_ops_event_function(su, orgs):
    a, _ = orgs
    comp = f"t{uuid.uuid4().hex[:6]}"
    with connect("ccm_app") as c:
        c.execute("SELECT ccm.ops_event(%s, 'send_rejected:limit_reached', %s, 'info')", (comp, a["org"]))
        c.execute("SELECT ccm.ops_event(%s, 'send_rejected:limit_reached', %s, 'error')", (comp, a["org"]))
        c.execute("SELECT ccm.ops_event(%s, 'webhook_signature_invalid')", (comp,))
        c.execute("SELECT ccm.ops_event(%s, 'webhook_signature_invalid', 'gibt-es-nicht', 'warn')", (comp,))
        with pytest.raises(psycopg.Error, match="ccm:invalid"):
            c.execute("SELECT ccm.ops_event('Bad Component', 'x')")
        with pytest.raises(psycopg.Error, match="ccm:invalid"):
            c.execute("SELECT ccm.ops_event(%s, 'x', NULL, 'fatal')", (comp,))
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.ops_event(%s, 'webhook_signature_invalid', NULL, 'info')", (comp,))
    rows = {(r["code"], r["org_id"]): r for r in su.execute("SELECT * FROM ccm.ops_events WHERE component = %s", (comp,))}
    assert rows[("send_rejected:limit_reached", a["org"])]["count"] == 2
    assert rows[("send_rejected:limit_reached", a["org"])]["level"] == "error"     # höchste Stufe bleibt
    assert rows[("webhook_signature_invalid", None)]["count"] == 3
    assert rows[("webhook_signature_invalid", None)]["level"] == "error"


def test_overviews_domains_change_requests(su, orgs, opc):
    a, b = orgs
    c, _ = opc()
    page = c.get("/api/admin/orgs", params={"limit": 1}).json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    nxt = c.get("/api/admin/orgs", params={"limit": 1, "cursor": page["next_cursor"]}).json()
    assert nxt["items"][0]["org_id"] != page["items"][0]["org_id"]
    assert c.get("/api/admin/orgs", params={"status": "weird"}).status_code == 422
    one = c.get("/api/admin/orgs", params={"q": a["org"]}).json()["items"]
    assert [o["org_id"] for o in one] == [a["org"]]
    assert one[0]["members"] == 1 and one[0]["sending_mode"] == "internal_only" and one[0]["warmup_stage"] == 1
    d = c.get(f"/api/admin/orgs/{a['org']}").json()
    assert d["org"]["org_id"] == a["org"] and len(d["usage_series"]) == 30
    assert d["senders"][0]["domain"] == f"notify.{a['org']}.test" and "api_key_enc" not in d["senders"][0]
    assert d["limits"]["effective"]["daily_cap"] == 150
    assert c.get("/api/admin/orgs/gibt-es-nicht").status_code == 404
    # Domains: Prüfergebnis festhalten, verifizieren
    su.execute("UPDATE ccm.sender_identities SET domain_status = 'pending' WHERE sender_id = %s", (a["sender"],))
    doms = c.get("/api/admin/domains", params={"status": "pending"}).json()["items"]
    assert any(x["sender_id"] == str(a["sender"]) for x in doms)
    r = c.post(f"/api/admin/domains/{a['sender']}/checks", json={"spf": "pass", "dkim": "pass", "dmarc": "missing", "note": "manuell"})
    assert r.status_code == 201, r.text
    assert c.post(f"/api/admin/domains/{a['sender']}/checks", json={"spf": "ok"}).status_code == 422
    r = c.post(f"/api/admin/domains/{a['sender']}/verify", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["previous"] == "pending"
    dom = next(x for x in c.get("/api/admin/domains").json()["items"] if x["sender_id"] == str(a["sender"]))
    assert dom["domain_status"] == "verified" and dom["last_check"]["dmarc"] == "missing"
    assert c.post(f"/api/admin/domains/{uuid.uuid4()}/verify", json={"reason": REASON}).status_code == 404
    # Änderungsanträge
    rid = su.execute("""INSERT INTO ccm.change_requests(org_id, kind, payload, requested_by)
                        VALUES (%s, 'org_deletion', '{}', %s) RETURNING request_id""", (a["org"], a["user"])).fetchone()["request_id"]
    items = c.get("/api/admin/change-requests").json()["items"]
    assert any(x["request_id"] == str(rid) for x in items)
    r = c.post(f"/api/admin/change-requests/{rid}/decide", json={"decision": "apply", "reason": REASON})
    assert r.status_code == 409 and r.json()["details"]["expected"] == f"END {a['org']}"
    r = c.post(f"/api/admin/change-requests/{rid}/decide", json={"decision": "reject", "reason": REASON})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert c.post(f"/api/admin/change-requests/{rid}/decide", json={"decision": "reject", "reason": REASON}).status_code == 409
    rid2 = su.execute("""INSERT INTO ccm.change_requests(org_id, kind, payload, requested_by)
                         VALUES (%s, 'plan_change', '{"plan_id": "pilot"}', %s) RETURNING request_id""",
                      (a["org"], a["user"])).fetchone()["request_id"]
    assert c.post(f"/api/admin/change-requests/{rid2}/decide", json={"decision": "apply", "reason": REASON}).json()["status"] == "applied"
    # Verbrauch, Missbrauch, Protokoll
    u = c.get("/api/admin/usage").json()
    assert u["totals"]["orgs"] >= 2 and len(u["series"]) == 30 and any(p["plan_id"] == "pilot" for p in u["by_plan"])
    ab = c.get("/api/admin/abuse").json()
    assert set(ab) >= {"over_thresholds", "emergency_brakes", "rejected_sends", "unsubscribe_spikes", "complaint_spikes",
                       "large_imports", "rate_limit_hits", "rejected_by_api"}
    au = c.get("/api/admin/audit", params={"org_id": a["org"]}).json()["items"]
    actions = [x["action"] for x in au]
    assert "admin.domain.verified" in actions and "admin.change_request.reject" in actions
    assert "change_request.applied" in actions                     # Eintrag der 040-Funktion (Betreiber)
    assert not any(x.startswith("admin.view.") for x in actions)


# ------------------------------------------------------------------ Mandanten sehen nichts davon
def test_tenant_cannot_reach_admin_data(su, orgs, api):
    a, _ = orgs
    tok = secrets.token_urlsafe(32)
    su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at, mfa) VALUES (%s,%s,%s, now() + interval '1 hour', true)",
               (h(tok), a["user"], a["org"]))
    with connect("ccm_app") as c:
        for t in ("operators", "quality_daily", "ops_events", "domain_checks", "plan_history", "org_feature_overrides"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(f"SELECT * FROM ccm.{t} LIMIT 1")
        for fn in ("ccm.quality_aggregate(3)", "ccm.ops_quality_alerts()", "ccm.limits_of('x')", "ccm.feature_flags('x')",
                   "ccm.admin_org_row('x')", "ccm.usage_raw('x', now())"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(f"SELECT {fn}")
        # eigene gültige Sitzung, aber kein Betreiber: Funktionen verweigern (not_found)
        with pytest.raises(psycopg.Error, match="ccm:not_found"):
            c.execute("SELECT ccm.admin_orgs(%s,NULL,NULL,NULL,NULL,NULL,NULL,NULL,10,NULL)", (h(tok),))
        with pytest.raises(psycopg.Error, match="ccm:not_found"):
            c.execute("SELECT ccm.admin_org_action(%s,%s,'pause','{}'::jsonb,%s,NULL)", (h(tok), a["org"], REASON))
        assert c.execute("SELECT * FROM ccm.operator_resolve(%s)", (h(tok),)).fetchall() == []
    with connect("ccm_worker") as w:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            w.execute("SELECT ccm.admin_orgs(%s,NULL,NULL,NULL,NULL,NULL,NULL,NULL,10,NULL)", (h(tok),))
    # bestehende Mandanten-API unverändert: Limits und Nutzung
    tenant = api(a, "owner")
    assert tenant.get("/api/org/usage").status_code == 200


# ------------------------------------------------------------------ Anmeldung mit MFA (nach Einspielen des Patches)
def _patched() -> bool:
    from ccm import app as A
    return "session_set_mfa" in inspect.getsource(A.auth_callback)


@pytest.mark.parametrize("amr,mfa", [(["pwd"], False), (["pwd", "otp"], True)])
def test_auth_callback_stores_mfa_after_patch(su, orgs, monkeypatch, amr, mfa):
    if not _patched():
        pytest.skip("docs/patches/app-admin.patch noch nicht eingespielt")
    from fastapi.testclient import TestClient
    from ccm import app as A
    from ccm import oidc
    a, _ = orgs
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (a["user"],)).fetchone()
    monkeypatch.setenv("CCM_OIDC_CLIENT_ID", "test-client")
    monkeypatch.setattr(oidc, "authorize_url", lambda s, n, ch: f"https://identity.test/authorize?state={s}")
    monkeypatch.setattr(oidc, "exchange", lambda code, ver: {"id_token": "t"})
    monkeypatch.setattr(oidc, "verify_id_token", lambda t, n: {"iss": u["identity_issuer"], "sub": u["identity_subject"],
                                                              "email": f"u@{a['org']}.test", "email_verified": True, "amr": amr})
    cl = TestClient(A.app, base_url="https://testserver")
    r = cl.get("/auth/login", follow_redirects=False)
    state = r.headers["location"].split("state=")[1]
    r = cl.get(f"/auth/callback?code=c&state={state}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/"
    tok = cl.cookies.get("__Host-ccm")
    cl.close()
    assert su.execute("SELECT mfa FROM ccm.sessions WHERE token_hash = %s", (h(tok),)).fetchone()["mfa"] is mfa
    A.LIMIT.hits.clear()
