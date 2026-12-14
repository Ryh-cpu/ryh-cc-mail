"""Strang Organisation: Einladungen (login_complete_v2 direkt in SQL und über HTTP), Mitglieder- und Rollenregeln,
Mandantentrennung, Sprache 'de', Kontingente, Abrechnungs-Ausgang (Idempotenz), Änderungsanträge, Export, Sitzungen,
Zitadel-Hilfen (gemockt, keine echte Verbindung zu Ryh Identity)."""
from __future__ import annotations

import hashlib
import inspect
import json
import secrets
import uuid

import httpx
import psycopg
import pytest

from .conftest import _dsn, connect, contact

ISS = "https://id.test"


def h(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


def new_tok() -> str:
    return secrets.token_urlsafe(32)


def add_member(su, org: str, role: str, email: str | None = None, status: str = "active") -> uuid.UUID:
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES (%s, %s, %s, 'M') RETURNING user_id""",
                     (ISS, f"sub-{uuid.uuid4()}", email or f"m-{uuid.uuid4().hex[:6]}@{org}.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, status, granted_by) VALUES (%s,%s,%s,%s,'test')",
               (org, uid, role, status))
    return uid


def invite(su, org: str, email: str, role: str = "sender") -> str:
    tok = new_tok()
    su.execute("SELECT ccm.invite_create(%s, NULL, %s, %s, %s)", (org, email, role, h(tok)))
    return tok


def login_v2(c, sub: str, email: str | None, verified=True, idorg=None, inv: str | None = None, pending: str | None = None):
    return c.execute("SELECT ccm.login_complete_v2(%s,%s,%s,%s,'Neu',%s,%s,%s,%s,'1 hour'::interval,NULL) AS r",
                     (ISS, sub, email, verified, idorg, h(inv) if inv else None, h(new_tok()),
                      h(pending) if pending else None)).fetchone()["r"]


def membership(su, org: str, sub: str):
    return su.execute("""SELECT m.role, m.status FROM ccm.memberships m JOIN ccm.users u USING (user_id)
                          WHERE m.org_id = %s AND u.identity_subject = %s""", (org, sub)).fetchone()


def audit_actions(su, org: str) -> list[str]:
    return [r["action"] for r in su.execute("SELECT action FROM ccm.audit WHERE org_id = %s ORDER BY id", (org,)).fetchall()]


@pytest.fixture()
def client(api, su):
    """client(org, user_id) -> TestClient mit eigener Sitzung für beliebige Mitglieder."""
    from fastapi.testclient import TestClient
    from ccm import app as A
    A.LIMIT.hits.clear()
    made = []

    def make(org: str | None = None, uid=None):
        c = TestClient(A.app, base_url="https://testserver")
        c.headers["X-CCM-Request"] = "1"
        if org:
            tok = new_tok()
            su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
                       (h(tok), uid, org))
            c.cookies.set("__Host-ccm", tok)
            c.session_token = tok
        made.append(c)
        return c
    yield make
    for c in made:
        c.close()


def tiny_plan(su, org: str, **caps) -> str:
    pid = "t" + uuid.uuid4().hex[:10]
    su.execute("INSERT INTO ccm.plans(plan_id, name, monthly_cap, max_members, max_contacts, storage_bytes) VALUES (%s,'T',100,%s,%s,%s)",
               (pid, caps.get("max_members"), caps.get("max_contacts"), caps.get("storage_bytes")))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (pid, org))
    return pid


# ------------------------------------------------------------------ Einladungen: login_complete_v2 direkt
def test_invite_binds_new_identity_and_is_single_use(su, orgs):
    a, _ = orgs
    tok = invite(su, a["org"], "Neu@Example.test", "sender")
    sub = f"z-{uuid.uuid4()}"
    with connect("ccm_app") as c:
        r = login_v2(c, sub, "neu@EXAMPLE.test", inv=tok)
        assert r["org_id"] == a["org"] and r["invite"] == "accepted"
        assert membership(su, a["org"], sub) == {"role": "sender", "status": "active"}
        inv = su.execute("SELECT status, accepted_by FROM ccm.invitations WHERE token_hash = %s", (h(tok),)).fetchone()
        assert inv["status"] == "accepted" and str(inv["accepted_by"]) == r["user_id"]
        # zweite Identität mit demselben Link: verbraucht
        sub2 = f"z-{uuid.uuid4()}"
        r2 = login_v2(c, sub2, "neu@example.test", inv=tok)
        assert r2 == {"error": "invite_used", "pending": False}
        assert membership(su, a["org"], sub2) is None
        # erneute Anmeldung ohne Einladung: normaler Login über (issuer, subject)
        assert login_v2(c, sub, "neu@example.test")["org_id"] == a["org"]
    acts = audit_actions(su, a["org"])
    assert "invite.accepted" in acts and "invite.rejected" in acts and "login" in acts


@pytest.mark.parametrize("case", ["expired", "wrong_email", "unverified", "wrong_identity_org", "revoked", "unknown"])
def test_invite_rejections(su, orgs, case):
    a, _ = orgs
    idorg = f"zorg-{uuid.uuid4().hex[:8]}"
    su.execute("UPDATE ccm.orgs SET identity_org_id = %s WHERE org_id = %s", (idorg, a["org"]))
    tok = invite(su, a["org"], "lan@example.test")
    email, verified, claim_org = "lan@example.test", True, idorg
    if case == "expired":
        su.execute("UPDATE ccm.invitations SET expires_at = now() - interval '1 second' WHERE token_hash = %s", (h(tok),))
    elif case == "wrong_email":
        email = "other@example.test"
    elif case == "unverified":
        verified = None
    elif case == "wrong_identity_org":
        claim_org = "zorg-fremd"
    elif case == "revoked":
        su.execute("UPDATE ccm.invitations SET status = 'revoked' WHERE token_hash = %s", (h(tok),))
    elif case == "unknown":
        tok = new_tok()
    expect = {"expired": "invite_expired", "wrong_email": "invite_email_mismatch", "unverified": "invite_email_unverified",
              "wrong_identity_org": "invite_org_mismatch", "revoked": "invite_invalid", "unknown": "invite_invalid"}[case]
    sub, ptok = f"z-{uuid.uuid4()}", new_tok()
    with connect("ccm_app") as c:
        r = login_v2(c, sub, email, verified=verified, idorg=claim_org, inv=tok, pending=ptok)
    assert r == {"error": expect, "pending": True}
    assert membership(su, a["org"], sub) is None
    assert su.execute("SELECT count(*) AS n FROM ccm.users WHERE identity_subject = %s", (sub,)).fetchone()["n"] == 0
    p = su.execute("SELECT email_verified, identity_org FROM ccm.pending_identities WHERE token_hash = %s", (h(ptok),)).fetchone()
    assert p["identity_org"] == claim_org and p["email_verified"] is bool(verified)
    if case != "unknown":   # Ablehnung bleibt protokolliert (Funktion wirft nicht)
        assert "invite.rejected" in audit_actions(su, a["org"])


def test_invite_with_matching_identity_org(su, orgs):
    a, _ = orgs
    idorg = f"zorg-{uuid.uuid4().hex[:8]}"
    su.execute("UPDATE ccm.orgs SET identity_org_id = %s WHERE org_id = %s", (idorg, a["org"]))
    tok = invite(su, a["org"], "lan@example.test", "viewer")
    sub = f"z-{uuid.uuid4()}"
    with connect("ccm_app") as c:
        assert login_v2(c, sub, "lan@example.test", idorg=idorg, inv=tok)["org_id"] == a["org"]
    assert membership(su, a["org"], sub)["role"] == "viewer"


def test_invite_existing_user_of_other_org_and_bad_invite_keeps_login(su, orgs):
    a, b = orgs
    sub = su.execute("SELECT identity_subject FROM ccm.users WHERE user_id = %s", (b["user"],)).fetchone()["identity_subject"]
    tok = invite(su, a["org"], "u@b-member.test", "admin")
    with connect("ccm_app") as c:
        r = login_v2(c, sub, "U@b-member.test", inv=tok)
        assert r["org_id"] == a["org"] and r["invite"] == "accepted"       # Sitzung in der einladenden Organisation
        assert membership(su, a["org"], sub)["role"] == "admin" and membership(su, b["org"], sub)["role"] == "owner"
        # abgelehnte Einladung verhindert die normale Anmeldung nicht
        bad = invite(su, a["org"], "jemand@example.test")
        r = login_v2(c, sub, "u@b-member.test", inv=bad)
        assert r["invite"] == "invite_email_mismatch" and r["org_id"] in (a["org"], b["org"])


def test_invite_disabled_membership_is_reactivated_but_disabled_account_not(su, orgs):
    a, _ = orgs
    uid = add_member(su, a["org"], "viewer", status="disabled")
    sub = su.execute("SELECT identity_subject FROM ccm.users WHERE user_id = %s", (uid,)).fetchone()["identity_subject"]
    tok = invite(su, a["org"], "back@example.test", "sender")
    with connect("ccm_app") as c:
        assert login_v2(c, sub, "back@example.test", inv=tok)["org_id"] == a["org"]
    assert membership(su, a["org"], sub) == {"role": "sender", "status": "active"}
    su.execute("UPDATE ccm.users SET status = 'disabled' WHERE user_id = %s", (uid,))
    tok2 = invite(su, a["org"], "back2@example.test", "sender")
    with connect("ccm_app") as c:
        assert login_v2(c, sub, "back2@example.test", inv=tok2)["error"] == "account_disabled"


def test_login_v2_without_invite_behaves_like_login_complete(su, orgs):
    a, _ = orgs
    sub = su.execute("SELECT identity_subject FROM ccm.users WHERE user_id = %s", (a["user"],)).fetchone()["identity_subject"]
    with connect("ccm_app") as c:
        r = login_v2(c, sub, "u@x.test")
        assert r["org_id"] == a["org"] and r["invite"] is None
        assert login_v2(c, f"unknown-{uuid.uuid4()}", "x@x.test") == {"error": "no_membership", "pending": False}


def test_invite_max_members(su, orgs, client):
    a, _ = orgs
    tiny_plan(su, a["org"], max_members=2)            # 1 owner vorhanden
    ow = client(a["org"], a["user"])
    r = ow.post("/api/org/invitations", json={"email": "eins@example.test", "role": "sender"})
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["invite_url"].startswith("https://") and "/auth/login?invite=" in first["invite_url"]
    r = ow.post("/api/org/invitations", json={"email": "zwei@example.test", "role": "sender"})
    assert r.status_code == 429 and r.json()["error"] == "limit_reached" and r.json()["details"]["kind"] == "members"
    # bei der Annahme zählt die tatsächliche Mitgliederzahl
    add_member(su, a["org"], "viewer")
    tok = first["invite_url"].split("invite=")[1]
    with connect("ccm_app") as c:
        assert login_v2(c, f"z-{uuid.uuid4()}", "eins@example.test", inv=tok, pending=new_tok())["error"] == "limit_reached"
    # widerrufen gibt den Platz frei
    su.execute("DELETE FROM ccm.memberships WHERE org_id = %s AND role = 'viewer'", (a["org"],))
    assert ow.delete(f"/api/org/invitations/{first['invitation_id']}").status_code == 204
    assert ow.post("/api/org/invitations", json={"email": "zwei@example.test", "role": "sender"}).status_code == 201
    assert ow.post("/api/org/invitations", json={"email": "ZWEI@example.test", "role": "viewer"}).json()["error"] in (
        "invite_exists", "limit_reached")


# ------------------------------------------------------------------ Einladungen über HTTP: Landeseite und Annahme
def test_invite_landing_and_accept_with_pending_identity(su, orgs, client):
    a, _ = orgs
    ow = client(a["org"], a["user"])
    r = ow.post("/api/org/invitations", json={"email": "lan.nguyen@example.test", "role": "admin"}).json()
    tok = r["invite_url"].split("invite=")[1]
    assert r["landing_url"].endswith(f"/invite/{tok}") and r["status"] == "pending" and r["delivery"] == "share_link"
    pub = client()
    info = pub.get(f"/api/invitations/{tok}").json()
    assert info["state"] == "valid" and info["role"] == "admin" and info["org"]["display_name"] == a["org"]
    assert info["email_hint"] == "l***@example.test" and info["login_url"] == f"/auth/login?invite={tok}"
    assert pub.get("/api/invitations/" + "x" * 43).status_code == 404
    assert pub.get("/api/invitations/kurz").status_code == 404
    # ohne ausstehende Identität: Anmeldung nötig
    r = pub.post(f"/api/invitations/{tok}/accept")
    assert r.status_code == 401 and r.json()["details"]["login_url"] == f"/auth/login?invite={tok}"
    # Identität mit falscher Adresse
    sub, ptok = f"z-{uuid.uuid4()}", new_tok()
    with connect("ccm_app") as c:
        assert login_v2(c, sub, "falsch@example.test", pending=ptok)["pending"] is True
    pub.cookies.set("__Host-ccm-pending", ptok)
    r = pub.post(f"/api/invitations/{tok}/accept")
    assert r.status_code == 403 and r.json()["error"] == "invite_email_mismatch"
    # richtige Identität
    sub2, ptok2 = f"z-{uuid.uuid4()}", new_tok()
    with connect("ccm_app") as c:
        login_v2(c, sub2, "Lan.Nguyen@example.test", pending=ptok2)
    pub2 = client()
    pub2.cookies.set("__Host-ccm-pending", ptok2)
    r = pub2.post(f"/api/invitations/{tok}/accept")
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "org_id": a["org"], "role": "admin"}
    me = pub2.get("/api/me").json()
    assert me["org"]["org_id"] == a["org"] and me["role"] == "admin"
    assert pub.get(f"/api/invitations/{tok}").json()["state"] == "used"
    assert su.execute("SELECT count(*) AS n FROM ccm.pending_identities WHERE token_hash = %s", (h(ptok2),)).fetchone()["n"] == 0
    # abgelaufen
    tok3 = invite(su, a["org"], "spaet@example.test")
    su.execute("UPDATE ccm.invitations SET expires_at = now() - interval '1 minute' WHERE token_hash = %s", (h(tok3),))
    info = pub.get(f"/api/invitations/{tok3}").json()
    assert info["state"] == "expired" and info["expired"] is True


def test_invitation_management_rules(su, orgs, client):
    a, _ = orgs
    admin = client(a["org"], add_member(su, a["org"], "admin"))
    assert admin.post("/api/org/invitations", json={"email": "o@example.test", "role": "owner"}).status_code == 403
    assert admin.post("/api/org/invitations", json={"email": "bad", "role": "sender"}).status_code == 422
    assert admin.post("/api/org/invitations", json={"email": "s@example.test", "role": "chef"}).status_code == 422
    r = admin.post("/api/org/invitations", json={"email": "s@example.test", "role": "sender"})
    assert r.status_code == 201
    inv_id = r.json()["invitation_id"]
    assert admin.post("/api/org/invitations", json={"email": "S@example.test", "role": "viewer"}).json()["error"] == "invite_exists"
    old = r.json()["invite_url"].split("invite=")[1]
    ren = admin.post(f"/api/org/invitations/{inv_id}/renew").json()
    assert ren["invite_url"] != r.json()["invite_url"]
    assert client().get(f"/api/invitations/{old}").status_code == 404        # altes Token ungültig
    items = admin.get("/api/org/invitations").json()["items"]
    assert [i["email"] for i in items] == ["s@example.test"]
    owner_inv = invite(su, a["org"], "o2@example.test", "owner")
    oid = su.execute("SELECT invitation_id FROM ccm.invitations WHERE token_hash = %s", (h(owner_inv),)).fetchone()["invitation_id"]
    assert admin.delete(f"/api/org/invitations/{oid}").status_code == 403    # admin verwaltet keine owner-Einladung
    assert admin.delete(f"/api/org/invitations/{inv_id}").status_code == 204
    assert admin.delete(f"/api/org/invitations/{inv_id}").status_code == 409
    acts = audit_actions(su, a["org"])
    assert {"invite.created", "invite.renewed", "invite.revoked"} <= set(acts)
    # nie Adressen im Protokoll
    for d in su.execute("SELECT details FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall():
        assert "@" not in json.dumps(d["details"])


# ------------------------------------------------------------------ Mitglieder und Rollen
def test_last_owner_protection(su, orgs, client):
    a, _ = orgs
    ow = client(a["org"], a["user"])
    me = str(a["user"])
    for call in (lambda: ow.patch(f"/api/org/members/{me}", json={"role": "admin"}),
                 lambda: ow.patch(f"/api/org/members/{me}", json={"status": "disabled"}),
                 lambda: ow.delete(f"/api/org/members/{me}")):
        r = call()
        assert r.status_code == 409 and r.json()["error"] == "last_owner"
    # ein deaktivierter zweiter owner zählt nicht
    o2 = add_member(su, a["org"], "owner", status="disabled")
    assert ow.patch(f"/api/org/members/{me}", json={"role": "admin"}).status_code == 409
    assert ow.patch(f"/api/org/members/{o2}", json={"status": "active"}).status_code == 200
    r = ow.patch(f"/api/org/members/{me}", json={"role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "admin" and r.json()["is_me"] is True


def test_admin_vs_owner_and_deactivation_revokes_sessions(su, orgs, client):
    a, _ = orgs
    admin_id = add_member(su, a["org"], "admin")
    sender_id = add_member(su, a["org"], "sender")
    admin = client(a["org"], admin_id)
    owner = str(a["user"])
    assert admin.patch(f"/api/org/members/{owner}", json={"role": "viewer"}).status_code == 403
    assert admin.delete(f"/api/org/members/{owner}").status_code == 403
    assert admin.post(f"/api/org/members/{owner}/sessions/revoke").status_code == 403
    assert admin.patch(f"/api/org/members/{sender_id}", json={"role": "owner"}).status_code == 403
    assert admin.patch(f"/api/org/members/{sender_id}", json={"role": "boss"}).status_code == 422
    r = admin.patch(f"/api/org/members/{sender_id}", json={"role": "viewer"})
    assert r.status_code == 200 and r.json()["role"] == "viewer"
    s = client(a["org"], sender_id)
    assert s.get("/api/me").status_code == 200
    r = admin.patch(f"/api/org/members/{sender_id}", json={"status": "disabled"})
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    assert s.get("/api/me").status_code == 401
    assert su.execute("SELECT count(*) AS n FROM ccm.sessions WHERE user_id = %s", (sender_id,)).fetchone()["n"] == 0
    assert admin.patch(f"/api/org/members/{sender_id}", json={"status": "active"}).json()["status"] == "active"
    s2 = client(a["org"], sender_id)
    assert admin.post(f"/api/org/members/{sender_id}/sessions/revoke").json() == {"revoked": 1}
    assert s2.get("/api/me").status_code == 401
    assert admin.delete(f"/api/org/members/{sender_id}").status_code == 204
    assert admin.delete(f"/api/org/members/{sender_id}").status_code == 404
    # owner darf owner ernennen
    ow = client(a["org"], a["user"])
    assert ow.patch(f"/api/org/members/{admin_id}", json={"role": "owner"}).json()["role"] == "owner"
    acts = audit_actions(su, a["org"])
    assert {"member.updated", "member.removed", "member.sessions_revoked"} <= set(acts)


def test_viewer_and_sender_cannot_manage(su, orgs, client):
    a, _ = orgs
    for role in ("viewer", "sender"):
        v = client(a["org"], add_member(su, a["org"], role))
        assert v.get("/api/org/roles").status_code == 200
        assert v.get("/api/org/settings").status_code == 200
        for r in (v.get("/api/org/invitations"),
                  v.post("/api/org/invitations", json={"email": "x@example.test", "role": "viewer"}),
                  v.patch(f"/api/org/members/{a['user']}", json={"role": "viewer"}),
                  v.delete(f"/api/org/members/{a['user']}"),
                  v.patch("/api/org/settings", json={"display_name": "X"}),
                  v.post("/api/org/change-requests", json={"kind": "sender_change", "payload": {"from_name": "X"}}),
                  v.post("/api/org/deletion-request", json={"confirm_org_id": a["org"]}),
                  v.get("/api/org/export")):
            assert r.status_code == 403 and r.json()["error"] == "forbidden", (role, r.request.url, r.text)
    # Rechte auch in der DB: viewer ruft Funktion direkt auf
    vid = add_member(su, a["org"], "viewer")
    with connect("ccm_app") as c:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        with pytest.raises(psycopg.errors.RaiseException, match="ccm:forbidden"):
            c.execute("SELECT ccm.invite_create(%s,%s,'x@example.test','viewer',%s)", (a["org"], vid, h(new_tok())))
        with pytest.raises(psycopg.errors.RaiseException, match="ccm:forbidden"):
            c.execute("SELECT ccm.invite_create(%s,NULL,'x@example.test','viewer',%s)", (a["org"], h(new_tok())))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT ccm.change_request_apply(gen_random_uuid(), 'x', NULL)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT ccm.billing_export(10, true)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT token_hash FROM ccm.invitations")


def test_roles_matrix(su, orgs, client):
    a, _ = orgs
    r = client(a["org"], a["user"]).get("/api/org/roles").json()
    m = {x["role"]: x["permissions"] for x in r["items"]}
    assert list(m) == ["owner", "admin", "sender", "viewer"] and r["my_role"] == "owner"
    assert "org.export" in m["owner"] and "org.export" not in m["admin"] and "org.members" in m["admin"]
    assert "messages.send" not in m["viewer"] and set(r["permissions"]) >= set(m["owner"])


def test_tenant_isolation(su, orgs, client):
    a, b = orgs
    ca = client(a["org"], a["user"])
    cb = client(b["org"], b["user"])
    binv = cb.post("/api/org/invitations", json={"email": "b@example.test", "role": "viewer"}).json()["invitation_id"]
    bcr = cb.post("/api/org/change-requests", json={"kind": "sender_change", "payload": {"from_name": "B"}}).json()["request_id"]
    bmember = add_member(su, b["org"], "sender")
    assert ca.patch(f"/api/org/members/{bmember}", json={"role": "viewer"}).status_code == 404
    assert ca.delete(f"/api/org/members/{bmember}").status_code == 404
    assert ca.post(f"/api/org/members/{bmember}/sessions/revoke").status_code == 404
    assert ca.post(f"/api/org/invitations/{binv}/renew").status_code == 404
    assert ca.delete(f"/api/org/invitations/{binv}").status_code == 404
    assert ca.delete(f"/api/org/change-requests/{bcr}").status_code == 404
    assert ca.get("/api/org/invitations").json()["items"] == []
    assert ca.get("/api/org/change-requests").json()["items"] == []
    assert membership(su, b["org"], su.execute("SELECT identity_subject FROM ccm.users WHERE user_id=%s",
                                               (bmember,)).fetchone()["identity_subject"])["role"] == "sender"
    # Funktionen prüfen den Mandanten der Transaktion
    with connect("ccm_app") as c:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        for q, args in (("SELECT ccm.quota_check(%s,'contacts',1)", (b["org"],)),
                        ("SELECT ccm.member_change(%s,%s,%s,'viewer',NULL)", (b["org"], b["user"], bmember)),
                        ("SELECT ccm.invite_create(%s,%s,'q@example.test','viewer',%s)", (b["org"], b["user"], h(new_tok())))):
            with pytest.raises(psycopg.errors.RaiseException, match="ccm:forbidden"):
                c.execute(q, args)


# ------------------------------------------------------------------ Einstellungen, Sprache
def test_settings_locale_de_timezone_legal(su, orgs, client):
    a, _ = orgs
    ow = client(a["org"], a["user"])
    s = ow.get("/api/org/settings").json()
    assert s["timezone"] == "Asia/Ho_Chi_Minh" and s["locales"] == ["en", "de", "vi"]
    r = ow.patch("/api/org/settings", json={"default_locale": "de", "timezone": "Europe/Berlin", "secondary_color": "#112233",
                                            "legal_name": "Verein e. V.", "legal_address": "Straße 1\n10115 Berlin",
                                            "legal_email": "Info@Verein.test", "legal_website": "https://verein.test/impressum",
                                            "legal_register": "VR 123"})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["default_locale"] == "de" and s["timezone"] == "Europe/Berlin" and s["legal_email"] == "info@verein.test"
    assert ow.get("/api/me").json()["org"]["default_locale"] == "de"
    bad = ow.patch("/api/org/settings", json={"default_locale": "fr", "timezone": "Mars/Base", "secondary_color": "red",
                                              "legal_email": "nope", "legal_website": "http://x.test", "legal_name": "a\nb",
                                              "display_name": ""})
    assert bad.status_code == 422
    assert set(bad.json()["details"]["fields"]) == {"default_locale", "timezone", "secondary_color", "legal_email",
                                                    "legal_website", "legal_name", "display_name"}
    assert ow.get("/api/org/settings").json()["timezone"] == "Europe/Berlin"     # nichts übernommen
    assert ow.patch("/api/org/settings", json={"secondary_color": None, "legal_website": ""}).json()["secondary_color"] is None
    # Benutzersprache 'de' (DB-Funktion; der API-Pfad /api/me/preferences folgt mit docs/patches/app-invite.patch)
    with connect("ccm_app") as c:
        c.execute("SELECT ccm.set_my_locale(%s, 'de')", (a["user"],))
        c.execute("SELECT ccm.set_my_locale(%s, 'fr')", (a["user"],))
    assert ow.get("/api/me").json()["locale"] == "de"
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE ccm.orgs SET default_locale = 'fr' WHERE org_id = %s", (a["org"],))
    assert "org.settings" in audit_actions(su, a["org"])


# ------------------------------------------------------------------ Kontingente
def test_quota_check(su, orgs):
    a, _ = orgs
    tiny_plan(su, a["org"], max_contacts=1, max_members=3)
    with connect("ccm_app") as c:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        q = c.execute("SELECT ccm.quota_check(%s,'contacts') AS q", (a["org"],)).fetchone()["q"]
        assert q == {"kind": "contacts", "limit": 1, "used": 0, "adding": 1, "allowed": True}
        contact(su, a["org"], "k1@example.test")
        q = c.execute("SELECT ccm.quota_check(%s,'contacts',1) AS q", (a["org"],)).fetchone()["q"]
        assert q["used"] == 1 and q["allowed"] is False
        invite(su, a["org"], "p@example.test")
        q = c.execute("SELECT ccm.quota_check(%s,'members',1) AS q", (a["org"],)).fetchone()["q"]
        assert q["used"] == 2 and q["allowed"] is True
        q = c.execute("SELECT ccm.quota_check(%s,'storage_bytes',0) AS q", (a["org"],)).fetchone()["q"]
        assert q["limit"] is None and q["allowed"] is True
        q = c.execute("SELECT ccm.quota_check(%s,'emails_month',5) AS q", (a["org"],)).fetchone()["q"]
        assert q["limit"] == 100
        with pytest.raises(psycopg.errors.RaiseException, match="ccm:invalid"):
            c.execute("SELECT ccm.quota_check(%s,'bananas')", (a["org"],))
    with connect("ccm_worker") as w:      # Worker darf ohne Mandantenkontext prüfen
        assert w.execute("SELECT ccm.quota_check(%s,'contacts',0) AS q", (a["org"],)).fetchone()["q"]["used"] == 1


def test_plan_and_monthly_usage_endpoints(su, orgs, client):
    a, _ = orgs
    ow = client(a["org"], a["user"])
    p = ow.get("/api/org/plan").json()
    assert p["plan"]["plan_id"] == "pilot" and p["plan"]["max_members"] == 25
    assert p["quotas"]["members"] == {"limit": 25, "used": 1}
    su.execute("""INSERT INTO ccm.usage_ledger(org_id, at, kind, quantity) VALUES
                  (%s, now(), 'email_sent', 2), (%s, now(), 'email_received', 1)""", (a["org"], a["org"]))
    m = ow.get("/api/org/usage/monthly?months=3").json()["items"]
    assert len(m) == 3 and m[0]["emails_sent"] == 2 and m[0]["emails_received"] == 1 and m[0]["closed"] is False
    v = client(a["org"], add_member(su, a["org"], "viewer"))
    assert v.get("/api/org/plan").status_code == 200          # usage.read hat jede Rolle


# ------------------------------------------------------------------ Abrechnung: Monatsabschluss idempotent
def test_billing_round_idempotent(su, orgs, client):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
    from ccm import db, w_org
    a, b = orgs
    su.execute("""INSERT INTO ccm.usage_ledger(org_id, at, kind, quantity) VALUES
                  (%(o)s, date_trunc('month', now()) - interval '10 days', 'email_sent', 3),
                  (%(o)s, date_trunc('month', now()) - interval '9 days', 'email_sent', 4),
                  (%(o)s, date_trunc('month', now()) - interval '9 days', 'email_reserved', 7),
                  (%(o)s, now(), 'email_sent', 5)""", {"o": a["org"]})
    period = su.execute("SELECT to_char(date_trunc('month', now() AT TIME ZONE 'UTC') - interval '1 month', 'YYYY-MM') AS p"
                        ).fetchone()["p"]
    pool = ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    old, db._pool = db._pool, pool          # Worker-Runde mit der Rolle ccm_worker
    try:
        assert w_org.org_round(force=True) >= 1
        assert w_org.org_round() == 0                 # gedrosselt
        assert w_org.org_round(force=True) == 0       # zweiter Lauf: nichts Neues
    finally:
        db._pool = old
        pool.close()
    ev = su.execute("SELECT * FROM ccm.billing_events WHERE org_id = %s", (a["org"],)).fetchall()
    assert len(ev) == 1
    assert ev[0]["quantity"] == 7 and ev[0]["kind"] == "emails_sent" and ev[0]["status"] == "pending"
    assert ev[0]["idempotency_key"] == f"{a['org']}:{period}:emails_sent" and ev[0]["plan_id"] == "pilot"
    assert su.execute("SELECT count(*) AS n FROM ccm.billing_events WHERE org_id = %s", (b["org"],)).fetchone()["n"] == 0
    # Export (Betreiber) markiert, Bestätigung setzt acked
    out = su.execute("SELECT ccm.billing_export(1000, false) AS r").fetchone()["r"]
    assert any(e["idempotency_key"] == ev[0]["idempotency_key"] for e in out)
    assert su.execute("SELECT status FROM ccm.billing_events WHERE event_id = %s", (ev[0]["event_id"],)).fetchone()["status"] == "pending"
    out = su.execute("SELECT ccm.billing_export(1000, true) AS r").fetchone()["r"]
    assert any(e["quantity"] == 7 and e["period"] == period for e in out)
    assert su.execute("SELECT ccm.billing_export(1000, true) AS r").fetchone()["r"] == []
    assert su.execute("SELECT ccm.billing_set_status(%s, 'acked') AS n", (ev[0]["idempotency_key"],)).fetchone()["n"] == 1
    assert su.execute("SELECT ccm.billing_set_status(%s, 'acked') AS n", (ev[0]["idempotency_key"],)).fetchone()["n"] == 0
    assert "billing.exported" in audit_actions(su, a["org"])
    m = client(a["org"], a["user"]).get("/api/org/usage/monthly?months=2").json()["items"]
    assert m[1]["period"] == period and m[1]["emails_sent"] == 7 and m[1]["billing_status"] == "acked" and m[1]["closed"]
    with pytest.raises(psycopg.errors.UniqueViolation):
        su.execute("INSERT INTO ccm.billing_events(org_id, period, kind, quantity, idempotency_key) VALUES (%s, %s, 'emails_sent', 1, 'x')",
                   (a["org"], period + "-01"))


def test_housekeeping_expires_invitations(su, orgs):
    a, _ = orgs
    tok = invite(su, a["org"], "alt@example.test")
    su.execute("UPDATE ccm.invitations SET expires_at = now() - interval '1 second' WHERE token_hash = %s", (h(tok),))
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.org_housekeeping() AS n").fetchone()["n"] >= 1
    assert su.execute("SELECT status FROM ccm.invitations WHERE token_hash = %s", (h(tok),)).fetchone()["status"] == "expired"
    # abgelaufene Einladung blockiert keine neue an dieselbe Adresse
    invite(su, a["org"], "alt@example.test")


# ------------------------------------------------------------------ Änderungsanträge, Löschantrag, Export
def test_change_requests_deletion_and_export(su, orgs, client):
    a, _ = orgs
    ow = client(a["org"], a["user"])
    admin = client(a["org"], add_member(su, a["org"], "admin"))
    bad = admin.post("/api/org/change-requests", json={"kind": "sender_change", "payload": {"from_name": "<x>", "reply_to": "nope"}})
    assert bad.status_code == 422 and set(bad.json()["details"]["fields"]) == {"from_name", "reply_to"}
    assert admin.post("/api/org/change-requests", json={"kind": "org_deletion"}).status_code == 422
    r = admin.post("/api/org/change-requests", json={"kind": "sender_change",
                                                     "payload": {"from_name": "Neuer Name", "reply_to": "Antwort@A.test"}})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    rid = r.json()["request_id"]
    assert admin.post("/api/org/change-requests", json={"kind": "sender_change", "payload": {"from_name": "Y"}}).status_code == 409
    assert admin.post("/api/org/change-requests", json={"kind": "plan_change", "payload": {"plan_id": "gibtsnicht"}}).status_code == 422
    su.execute("SELECT ccm.change_request_apply(%s, 'betreiber', 'geprüft')", (rid,))
    s = su.execute("SELECT from_name, reply_to FROM ccm.sender_identities WHERE org_id = %s AND is_default", (a["org"],)).fetchone()
    assert s == {"from_name": "Neuer Name", "reply_to": "antwort@a.test"}
    assert ow.get("/api/org/change-requests").json()["items"][0]["status"] == "applied"
    with pytest.raises(psycopg.errors.RaiseException, match="ccm:request_closed"):
        su.execute("SELECT ccm.change_request_reject(%s, 'betreiber', NULL)", (rid,))
    # Löschantrag: nur owner, mit Bestätigung
    assert admin.post("/api/org/deletion-request", json={"confirm_org_id": a["org"]}).status_code == 403
    assert ow.post("/api/org/deletion-request", json={"confirm_org_id": "falsch"}).status_code == 422
    r = ow.post("/api/org/deletion-request", json={"confirm_org_id": a["org"], "reason": "Verein aufgelöst"})
    assert r.status_code == 201 and r.json()["kind"] == "org_deletion"
    assert ow.post("/api/org/deletion-request", json={"confirm_org_id": a["org"]}).status_code == 409
    assert admin.delete(f"/api/org/change-requests/{r.json()['request_id']}").status_code == 403
    # Export: nur owner
    assert admin.get("/api/org/export").status_code == 403
    e = ow.get("/api/org/export")
    assert e.status_code == 200 and "attachment" in e.headers["content-disposition"]
    d = e.json()
    assert d["format"] == "ryhcc-mail.org-export.v1" and d["org"]["org_id"] == a["org"]
    assert len(d["members"]) == 2 and "contacts" in d["counts"] and len(d["usage_monthly"]) == 24
    assert {"org.export", "org.deletion_requested", "change_request.created", "change_request.applied"} <= set(audit_actions(su, a["org"]))
    # Betreiber führt die Löschung aus: Organisation beendet, Sitzungen weg
    su.execute("SELECT ccm.change_request_apply(%s, 'betreiber', NULL)", (r.json()["request_id"],))
    o = su.execute("SELECT status, sending_mode FROM ccm.orgs WHERE org_id = %s", (a["org"],)).fetchone()
    assert o == {"status": "ended", "sending_mode": "locked"}
    assert ow.get("/api/me").status_code == 401


# ------------------------------------------------------------------ Sitzungen
def test_my_sessions(su, orgs, client):
    a, b = orgs
    c1 = client(a["org"], a["user"])
    c2 = client(a["org"], a["user"])
    c3 = client(a["org"], a["user"])
    other = client(b["org"], b["user"])
    items = c1.get("/api/me/sessions").json()["items"]
    assert len(items) == 3 and sum(i["is_current"] for i in items) == 1
    sid2 = hashlib.sha256(h(c2.session_token)).hexdigest()[:32]
    assert sid2 in {i["session_id"] for i in items}
    assert c1.delete("/api/me/sessions/" + "0" * 32).status_code == 404
    assert c1.delete("/api/me/sessions/zz").status_code == 404
    # fremde Sitzung nicht beendbar
    sid_other = hashlib.sha256(h(other.session_token)).hexdigest()[:32]
    assert c1.delete(f"/api/me/sessions/{sid_other}").status_code == 404
    assert other.get("/api/me").status_code == 200
    assert c1.delete(f"/api/me/sessions/{sid2}").status_code == 204
    assert c2.get("/api/me").status_code == 401
    assert c1.post("/api/me/sessions/revoke-others").json() == {"revoked": 1}
    assert c3.get("/api/me").status_code == 401 and c1.get("/api/me").status_code == 200
    assert "session.revoked" in audit_actions(su, a["org"])


# ------------------------------------------------------------------ Zitadel-Hilfen (gemockt)
def test_identity_helpers():
    from ccm import identity as I
    claims = {"iss": "https://identity.example/", "sub": "123", "email": " Lan@Example.TEST ", "email_verified": True,
              "name": "Lan", I.RESOURCE_OWNER_ID: "org-1",
              I.ROLES_CLAIM: {"sender": {"org-1": "a.example"}, "owner": {"org-2": "b.example"}},
              "urn:zitadel:iam:org:project:9876:roles": {"admin": {"org-1": "a.example"}}}
    c = I.parse_claims(claims)
    assert c.issuer == "https://identity.example" and c.email == "lan@example.test" and c.email_verified is True
    assert c.resource_owner_id == "org-1" and set(c.roles) == {"sender", "owner", "admin"}
    assert I.parse_claims({**claims, "email_verified": "false"}).email_verified is False
    assert I.parse_claims({k: v for k, v in claims.items() if k != "email_verified"}).email_verified is False
    with pytest.raises(ValueError):
        I.parse_claims({"sub": "x"})
    assert I.invite_reject_reason(c, "LAN@example.test", "org-1") is None
    assert I.invite_reject_reason(c, "x@example.test", None) == "invite_email_mismatch"
    assert I.invite_reject_reason(c, "lan@example.test", "org-9") == "invite_org_mismatch"
    # Rollenabbildung: standardmäßig aus; eingeschaltet höchste Rolle nur für die passende Organisation
    assert I.map_project_roles(c, "org-1") is None
    assert I.map_project_roles(c, "org-1", enabled=True) == "admin"
    assert I.map_project_roles(c, "org-2", enabled=True) == "owner"
    assert I.map_project_roles(c, "org-3", enabled=True) is None and I.map_project_roles(c, None, enabled=True) is None

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer at-1" and req.url.host == "identity.example"
        return httpx.Response(200, json={"sub": "123", "email": "lan@example.test", "email_verified": True})
    info = I.userinfo("https://identity.example/oidc/v1/userinfo", "at-1", transport=httpx.MockTransport(handler))
    assert I.userinfo_matches(claims, info) and not I.userinfo_matches({"sub": "999"}, info)
    with pytest.raises(ValueError):
        I.userinfo("http://identity.example/userinfo", "at-1", transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        I.userinfo("https://identity.example/u", "at", transport=httpx.MockTransport(lambda r: httpx.Response(401)))


# ------------------------------------------------------------------ Anmeldung mit Einladung über /auth/* (nach Einspielen des Patches)
def _patched() -> bool:
    from ccm import app as A
    return "login_complete_v2" in inspect.getsource(A.auth_callback)


def test_auth_flow_with_invite_after_patch(su, orgs, client, monkeypatch):
    if not _patched():
        pytest.skip("docs/patches/app-invite.patch noch nicht eingespielt")
    from ccm import app as A
    from ccm import oidc
    a, _ = orgs
    monkeypatch.setenv("CCM_OIDC_CLIENT_ID", "test-client")
    monkeypatch.setattr(oidc, "authorize_url", lambda s, n, ch: f"https://identity.test/authorize?state={s}")
    claims = {"iss": ISS, "sub": f"z-{uuid.uuid4()}", "email": "mai@example.test", "email_verified": True, "name": "Mai"}
    monkeypatch.setattr(oidc, "exchange", lambda code, ver: {"id_token": "t"})
    monkeypatch.setattr(oidc, "verify_id_token", lambda t, n: dict(claims))

    def run(tok: str, cl):
        r = cl.get(f"/auth/login?invite={tok}", follow_redirects=False)
        assert r.status_code == 302
        state = r.headers["location"].split("state=")[1]
        assert cl.cookies.get("__Host-ccm-login") == state
        return cl.get(f"/auth/callback?code=c&state={state}", follow_redirects=False)

    tok = invite(su, a["org"], "mai@example.test", "sender")
    # falsche Adresse: zurück zur Landeseite mit Grund, ausstehende Identität gesetzt
    claims["email"] = "anders@example.test"
    r = run(tok, client())
    assert r.headers["location"] == f"/invite/{tok}?error=invite_email_mismatch"
    assert "__Host-ccm-pending" in r.headers.get("set-cookie", "")
    claims["email"] = "mai@example.test"
    cl = client()
    r = run(tok, cl)
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert cl.get("/api/me").json()["org"]["org_id"] == a["org"]
    assert membership(su, a["org"], claims["sub"])["role"] == "sender"
    assert cl.patch("/api/me/preferences", json={"locale": "de"}).status_code == 200
    assert cl.get("/api/me").json()["locale"] == "de"
    A.LIMIT.hits.clear()
