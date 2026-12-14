"""Strang SaaS-Organisationsebene: Tarif vs. Schranken (/api/features), geschlossene/offene Registrierung, Slug-Regeln, Logo-
Signaturen, eigene Rollen ohne Rechteausweitung, Sicherheitsrichtlinien (Sitzungsdauer, Domains, Weiterleitung, Anhänge),
Aufbewahrung inkl. legal_hold und Worker, Rechnungen/Zusatzpakete, Support-Isolation, Systemmeldungen, Betreiber-Endpunkte."""
from __future__ import annotations

import io
import pathlib
import time
import uuid
from contextlib import contextmanager

import psycopg
import pytest

from .conftest import connect, contact, make_org

APP_SRC = (pathlib.Path(__file__).resolve().parent.parent / "ccm" / "app.py").read_text(encoding="utf-8")
PATCH_WEBP = "WEBP" in APP_SRC and '"PNG", "JPEG", "WEBP"' in APP_SRC
PATCH_ATT_POLICY = "attachment_ext_allowed" in APP_SRC


def new_org(su, mode: str = "internal_only") -> dict:
    return make_org(su, f"s-{uuid.uuid4().hex[:8]}", mode)


def add_member(su, org: str, role: str) -> uuid.UUID:
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, 'M') RETURNING user_id""",
                     (f"sub-{uuid.uuid4()}", f"m-{uuid.uuid4().hex[:6]}@{org}.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (org, uid, role))
    return uid


def as_user(api, o: dict, uid, role: str):
    """TestClient für ein weiteres Mitglied (api() setzt die Rolle des Org-Inhabers – hier ein eigenes dict)."""
    return api({"org": o["org"], "user": uid}, role)


@contextmanager
def worker_cursor():
    with connect("ccm_worker") as conn, conn.cursor() as cur:
        yield cur


@pytest.fixture(scope="module", autouse=True)
def _migration_170(schema):
    """test_review_fixes spielt 050 erneut ein (ohne spätere Migrationen) und ersetzt damit u. a. mailbox_purge_due.
    Wie im Betrieb gilt die letzte Fassung: 170 erneut einspielen (zugleich Wiederholbarkeits-Test der Migration)."""
    from .conftest import SUPER
    sql = (pathlib.Path(__file__).resolve().parent.parent / "sql" / "170_saas.sql").read_text(encoding="utf-8")
    with psycopg.connect(SUPER, autocommit=True) as c:
        c.execute(sql)
        c.execute(sql)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from ccm import app as A
    for k in ("CCM_SIGNUP_OPEN", "CCM_SIGNUP_PLAN", "CCM_AI_ENABLED", "CCM_AI_PROVIDER", "CCM_AI_ANTHROPIC_KEY",
              "CCM_ADMIN_ALLOW_NO_MFA", "MAILCOW_API_URL", "MAILCOW_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    for k in [k for k in A.LIMIT.hits if k.startswith(("signup", "support"))]:
        A.LIMIT.hits.pop(k, None)
    yield


@pytest.fixture()
def cleanup_roles(su):
    yield
    su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE role ~ '^c_'")
    su.execute("DELETE FROM ccm.role_permissions WHERE role ~ '^c_'")
    su.execute("DELETE FROM ccm.custom_roles")


def anon():
    from fastapi.testclient import TestClient
    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-CCM-Request"] = "1"
    return c


def make_operator(su, o: dict, role: str = "operator_admin"):
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                  VALUES (%s,%s,'Op',%s,'test')""", (u["identity_issuer"], u["identity_subject"], role))
    su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (o["user"],))


@pytest.fixture()
def opc(su, api):
    def make(role: str = "operator_admin"):
        o = new_org(su)
        c = api(o, "viewer")
        make_operator(su, o, role)
        return c
    return make


# =====================================================================================================
# 1  Tarif-Berechtigung vs. Schranken
# =====================================================================================================
def test_pilot_plan_entitles_all_products_but_keeps_flags(su):
    f = su.execute("SELECT features FROM ccm.plans WHERE plan_id = 'pilot'").fetchone()["features"]
    for k in ("ai", "tracking", "ab_tests", "polls", "preference_center", "archive", "migration", "collab", "webmail",
              "mailboxes", "delegation", "retention", "support", "campaigns", "inbox", "attachments", "contacts_import"):
        assert f[k] is True, k
    assert su.execute("SELECT plan_id FROM ccm.plans WHERE plan_id = 'trial'").fetchone()


def test_features_gates_block_despite_entitlement(su, api, monkeypatch):
    su.execute("""UPDATE ccm.plans SET features = features || '{"ai": true, "tracking": true}'::jsonb WHERE plan_id = 'pilot'""")
    o = new_org(su, "internal_only")
    c = api(o, "viewer")
    f = c.get("/api/features").json()["features"]
    ai, tr = f["ai"], f["tracking"]
    assert ai["entitled"] is True and ai["enabled"] is False
    assert {"ai_global_off", "ai_org_consent_missing", "ai_provider_missing"} <= set(ai["blocked_by"])
    assert "plan" not in ai["blocked_by"]
    assert tr["entitled"] is True and tr["enabled"] is False
    assert {"tracking_org_off", "tracking_legal_basis_missing"} <= set(tr["blocked_by"])
    assert f["campaigns"]["entitled"] is True and {"marketing_not_approved", "internal_only"} <= set(f["campaigns"]["blocked_by"])
    assert f["external_sending"]["blocked_by"] == ["internal_only"]
    assert "mail_infrastructure_pending" in f["mailboxes"]["blocked_by"]
    assert f["inbox"]["blocked_by"] == ["inbox_not_enabled"]
    # KI: Betreiber schaltet ein, Anbieter vorhanden – Inhaber-Freigabe fehlt weiterhin, KI-Endpunkte blockieren
    monkeypatch.setenv("CCM_AI_ENABLED", "1")
    monkeypatch.setenv("CCM_AI_PROVIDER", "mock")
    ai = c.get("/api/features").json()["features"]["ai"]
    assert ai["blocked_by"] == ["ai_org_consent_missing"] and ai["enabled"] is False
    owner = api(o)
    r = owner.post("/api/ai/compose", json={"instructions": "Hallo"})
    assert r.status_code >= 400 and r.json()["error"] in ("ai_disabled", "ai_confirmation_required")
    # Tracking: Tarif erlaubt, aber Einstellungen bleiben „aus“ (kein Opt-in, keine Rechtsgrundlage)
    s = owner.get("/api/tracking/settings").json()
    assert s["mode"] == "off"
    # Tarif entzieht: 'plan' erscheint, Schranken bleiben zusätzlich sichtbar
    su.execute("INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by) VALUES (%s,'ai',false,'test')", (o["org"],))
    ai = c.get("/api/features").json()["features"]["ai"]
    assert ai["entitled"] is False and ai["blocked_by"][0] == "plan"
    # locked: Versand gesperrt
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (o["org"],))
    assert "sending_locked" in c.get("/api/features").json()["features"]["external_sending"]["blocked_by"]
    # live + Marketing freigegeben: Kampagnen frei
    su.execute("UPDATE ccm.orgs SET sending_mode='live', live_approved_by='t', live_approved_at=now(), marketing_enabled=true "
               "WHERE org_id = %s", (o["org"],))
    f = c.get("/api/features").json()["features"]
    assert f["campaigns"]["enabled"] is True and f["marketing"]["enabled"] is True and f["external_sending"]["enabled"] is True
    assert anon().get("/api/features").status_code == 401


# =====================================================================================================
# 2  Registrierung
# =====================================================================================================
def signup_body(slug: str, email: str = "founder@example.org", **kw) -> dict:
    from ccm import r_saas
    d = {"display_name": "Founder", "email": email,
         "org": {"display_name": "My Org", "slug": slug, "kind": "business", "legal_name": "My Org GmbH", "country": "DE",
                 "address": "Street 1\n10115 Berlin", "default_locale": "de", "timezone": "Europe/Berlin",
                 "primary_color": "#112233", "sender": {"from_name": "My Org", "from_email": "news@myorg.example",
                                                         "reply_to": "hello@myorg.example"}, "domain": "myorg.example"},
         "migration": {"provider": "zoho"}, "invites": ["colleague@example.org"], "later": ["domain", "team"],
         "form_token": r_saas._form_token(int(time.time()) - 30)}
    d.update(kw)
    return d


def test_registration_closed_by_default(su):
    c = anon()
    assert c.get("/api/signup/status").json() == {"open": False}
    for r in (c.post("/api/signup", json=signup_body(f"x{uuid.uuid4().hex[:8]}")), c.get("/api/signup/form"),
              c.post("/api/signup/verify", json={"token": "x" * 43})):
        assert r.status_code == 403 and r.json()["error"] == "registration_closed"
    assert su.execute("SELECT count(*) AS n FROM ccm.signups").fetchone()["n"] == 0
    # Slug-Prüfung ist auch geschlossen erlaubt
    assert c.get("/api/signup/slug", params={"value": "admin"}).json() == {"value": "admin", "available": False, "reason": "reserved"}


def test_slug_rules(su):
    o = new_org(su)
    c = anon()

    def chk(v):
        return c.get("/api/signup/slug", params={"value": v}, headers={"X-Forwarded-For": "203.0.113.7"}).json()
    for bad in ("a", "-abc", "abc-", "a--b", "a_b", "äbc", "x" * 41, "", "ab c"):
        assert chk(bad)["reason"] == "invalid_format", bad
    for res in ("admin", "api", "www", "support", "ryh", "ryhcc", "postmaster"):
        assert chk(res)["reason"] == "reserved", res
    assert chk(o["org"]) == {"value": o["org"], "available": False, "reason": "taken"}
    free = f"neu-{uuid.uuid4().hex[:6]}"
    assert chk(free.upper()) == {"value": free, "available": True, "reason": None}


def test_slug_rate_limited():
    c = anon()
    codes = [c.get("/api/signup/slug", params={"value": "abc"}, headers={"X-Forwarded-For": "198.51.100.9"}).status_code
             for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429


def test_signup_open_end_to_end(su, monkeypatch):
    from ccm import r_saas
    monkeypatch.setenv("CCM_SIGNUP_OPEN", "1")
    sent = []
    monkeypatch.setattr(r_saas, "deliver_verification", lambda email, tok, loc: sent.append((email, tok, loc)) or True)
    c = anon()
    form = c.get("/api/signup/form").json()
    assert form["honeypot_field"] == "website" and form["min_seconds"] == r_saas.SIGNUP_MIN_SECONDS
    slug = f"new-{uuid.uuid4().hex[:6]}"
    # Bot-Schutz: zu schnell, gefälschtes Formular-Token, Honeypot (still angenommen, nichts gespeichert)
    r = c.post("/api/signup", json=signup_body(slug, form_token=form["form_token"]))
    assert r.status_code == 422 and r.json()["details"]["fields"]["form_token"] == "too_fast"
    r = c.post("/api/signup", json=signup_body(slug, form_token="123.abc"))
    assert r.status_code == 422 and r.json()["details"]["fields"]["form_token"] == "invalid"
    assert c.post("/api/signup", json=signup_body(slug, website="http://spam")).status_code == 202
    assert su.execute("SELECT count(*) AS n FROM ccm.signups WHERE slug = %s", (slug,)).fetchone()["n"] == 0 and not sent
    # Prüfung der Felder (Lovable-Feldnamen)
    bad = signup_body(slug)
    bad["org"] = {**bad["org"], "kind": "company", "default_locale": "fr", "primary_color": "red"}
    r = c.post("/api/signup", json=bad)
    assert r.status_code == 422 and {"org.kind", "org.default_locale", "org.primary_color"} <= set(r.json()["details"]["fields"])
    r = c.post("/api/signup", json=signup_body("admin"))
    assert r.status_code == 422 and r.json()["details"]["fields"]["org.slug"] == "reserved"
    # gültig: 202, Token nur als Hash gespeichert, Bestätigungsmail (gemockt)
    r = c.post("/api/signup", json=signup_body(slug))
    assert r.status_code == 202 and r.json()["status"] == "pending_verification"
    assert len(sent) == 1 and sent[0][0] == "founder@example.org" and sent[0][2] == "de"
    tok = sent[0][1]
    row = su.execute("SELECT * FROM ccm.signups WHERE slug = %s", (slug,)).fetchone()
    assert row["status"] == "pending" and tok not in str(row["payload"]) and bytes(row["token_hash"]) != tok.encode()
    assert c.get("/api/signup/slug", params={"value": slug}).json()["reason"] == "taken"       # reserviert, solange offen
    # Bestätigung
    assert c.post("/api/signup/verify", json={"token": "y" * 43}).status_code == 410
    r = c.post("/api/signup/verify", json={"token": tok})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["org_id"] == slug and out["plan_id"] == "trial" and "/auth/login?invite=" in out["invite_url"]
    org = su.execute("SELECT * FROM ccm.orgs WHERE org_id = %s", (slug,)).fetchone()
    assert (org["status"], org["sending_mode"], org["marketing_enabled"], org["plan_id"]) == ("onboarding", "locked", False, "trial")
    assert (org["country"], org["org_kind"], org["default_locale"], org["primary_color"]) == ("DE", "business", "de", "#112233")
    inv = su.execute("SELECT * FROM ccm.invitations WHERE org_id = %s", (slug,)).fetchall()
    assert len(inv) == 1 and inv[0]["role"] == "owner" and inv[0]["email_norm"] == "founder@example.org"
    assert inv[0]["created_by"] is None and inv[0]["created_by_label"] == "signup"
    ob = su.execute("SELECT later, data FROM ccm.onboarding WHERE org_id = %s", (slug,)).fetchone()
    assert sorted(ob["later"]) == ["domain", "team"] and ob["data"]["migration"] == {"provider": "zoho"}
    assert su.execute("SELECT payload FROM ccm.signups WHERE slug = %s", (slug,)).fetchone()["payload"] == {}
    assert c.post("/api/signup/verify", json={"token": tok}).status_code == 410             # nur einmal
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action = 'org.created'", (slug,)).fetchone()["n"] == 1


def test_signup_rate_limit(monkeypatch):
    monkeypatch.setenv("CCM_SIGNUP_OPEN", "1")
    c = anon()
    codes = [c.post("/api/signup", json={"x": 1}, headers={"X-Forwarded-For": "192.0.2.44"}).status_code for _ in range(11)]
    assert codes[:10] == [422] * 10 and codes[10] == 429


# =====================================================================================================
# Logo (bestehender Endpunkt PUT /api/org/logo; WebP/Signaturen über Patch saas-app-logo-webp)
# =====================================================================================================
def _img(fmt: str) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (200, 10, 10)).save(buf, fmt)
    return buf.getvalue()


def test_logo_magic_bytes(su, api):
    o = new_org(su)
    c = api(o)
    assert c.put("/api/org/logo", files={"file": ("l.png", _img("PNG"), "image/png")}).status_code == 200
    assert c.put("/api/org/logo", files={"file": ("l.jpg", _img("JPEG"), "image/jpeg")}).status_code == 200
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    for name, data in (("l.svg", svg), ("l.gif", _img("GIF")), ("l.png", b"\x89PNG\r\n\x1a\n" + b"x" * 100), ("l.png", b"hello")):
        r = c.put("/api/org/logo", files={"file": (name, data, "image/png")})
        assert r.status_code == 415 and r.json()["error"] == "file_type_not_allowed", name
    assert c.put("/api/org/logo", files={"file": ("l.png", b"\x89PNG\r\n\x1a\n" + b"0" * 524288, "image/png")}).status_code == 413
    assert api(o, "sender").put("/api/org/logo", files={"file": ("l.png", _img("PNG"), "image/png")}).status_code == 403
    stored = bytes(su.execute("SELECT logo_png FROM ccm.orgs WHERE org_id = %s", (o["org"],)).fetchone()["logo_png"])
    assert stored.startswith(b"\x89PNG")                                    # immer neu als PNG kodiert
    if not PATCH_WEBP:
        pytest.skip("WebP-Logo erst mit docs/patches/saas-app-logo-webp.patch")
    assert api(o).put("/api/org/logo", files={"file": ("l.webp", _img("WEBP"), "image/webp")}).status_code == 200


# =====================================================================================================
# 4  Rollen
# =====================================================================================================
def test_roles_list_and_system_roles_immutable(su, api, cleanup_roles):
    o = new_org(su)
    c = api(o)
    r = c.get("/api/roles").json()
    assert [x["id"] for x in r["items"]] == ["owner", "admin", "sender", "viewer"]
    assert all(x["system"] for x in r["items"]) and r["items"][0]["members"] == 1
    assert "org.delete" not in r["catalogue"] and "billing.manage" not in r["catalogue"] and "contacts.read" in r["catalogue"]
    for rid in ("owner", "admin", "sender", "viewer"):
        assert c.put(f"/api/roles/{rid}", json={"permissions": ["contacts.read"]}).json()["error"] == "system_role_immutable"
        assert c.delete(f"/api/roles/{rid}").status_code == 409
    assert api(o, "sender").post("/api/roles", json={"name": "X", "permissions": ["contacts.read"]}).status_code == 403


def test_custom_roles_no_escalation(su, api, cleanup_roles):
    o, other = new_org(su), new_org(su)
    owner = api(o)
    # nicht zuweisbare Rechte: gefährlich, nur Inhaber, unbekannt
    for perms in (["org.delete"], ["billing.read"], ["org.roles"], ["org.security"], ["suppressions.manage"], ["contacts.export"],
                  ["nope.perm"], ["contacts.read", "org.members"]):
        r = owner.post("/api/roles", json={"name": "Böse", "permissions": perms})
        assert r.status_code == 422 and r.json()["details"]["fields"]["permissions"] == "not_assignable", perms
    assert owner.post("/api/roles", json={"name": "admin", "permissions": ["contacts.read"]}).status_code == 422
    r = owner.post("/api/roles", json={"name": "Redaktion", "permissions": ["contacts.read", "contacts.write", "campaigns.read"]})
    assert r.status_code == 201, r.text
    role = r.json()
    assert role["system"] is False and role["permissions"] == ["campaigns.read", "contacts.read", "contacts.write"]
    assert owner.post("/api/roles", json={"name": "redaktion", "permissions": ["contacts.read"]}).status_code == 409
    # admin darf keine Rolle mit Rechten anlegen, die er selbst nicht hat
    adm_uid = add_member(su, o["org"], "admin")
    adm = as_user(api, o, adm_uid, "admin")
    su.execute("DELETE FROM ccm.role_permissions WHERE role = 'admin' AND permission = 'contacts.import'")
    try:
        r = adm.post("/api/roles", json={"name": "Löscher", "permissions": ["contacts.read", "contacts.import"]})
        assert r.status_code == 403 and r.json()["details"]["reason"] == "exceeds_own_permissions"
        # Rolle mit contacts.import (vom Inhaber) darf der admin auch nicht zuweisen
        rid2 = owner.post("/api/roles", json={"name": "Löscher", "permissions": ["contacts.import"]}).json()["id"]
        s_uid = add_member(su, o["org"], "sender")
        r = adm.post(f"/api/roles/{rid2}/members", json={"user_id": str(s_uid)})
        assert r.status_code == 403 and r.json()["details"]["reason"] == "exceeds_own_permissions"
    finally:
        su.execute("INSERT INTO ccm.role_permissions(role, permission) VALUES ('admin','contacts.import') ON CONFLICT DO NOTHING")
    # Zuweisung: Mitglied erhält genau die Rechte der Rolle
    m_uid = add_member(su, o["org"], "sender")
    r = owner.post(f"/api/roles/{role['id']}/members", json={"user_id": str(m_uid)})
    assert r.status_code == 200 and r.json()["role"] == role["role_key"] and r.json()["old_role"] == "sender"
    from ccm import app as A
    import hashlib
    import secrets
    tok = secrets.token_urlsafe(32)
    su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
               (hashlib.sha256(tok.encode()).digest(), m_uid, o["org"]))
    from fastapi.testclient import TestClient
    m = TestClient(A.app, base_url="https://testserver")
    m.cookies.set("__Host-ccm", tok)
    m.headers["X-CCM-Request"] = "1"
    assert m.get("/api/contacts").status_code == 200
    assert m.post("/api/roles", json={"name": "Y", "permissions": ["contacts.read"]}).status_code == 403
    assert m.post("/api/messages", json={"mode": "conversation"}).status_code == 403          # messages.write fehlt
    assert m.get("/api/org/security").status_code == 403
    assert next(x for x in owner.get("/api/roles").json()["items"] if x["id"] == role["id"])["members"] == 1
    # Rechte entziehen wirkt sofort
    assert owner.put(f"/api/roles/{role['id']}", json={"permissions": ["campaigns.read"]}).status_code == 200
    assert m.get("/api/contacts").status_code == 403
    m.close()
    # Inhaber behalten ihre Rolle; fremde Organisation; direkte SQL-Umgehung
    r = owner.post(f"/api/roles/{role['id']}/members", json={"user_id": str(o["user"])})
    assert r.status_code == 403 and r.json()["details"]["reason"] == "owner_role_fixed"
    ob = api(other)
    assert role["id"] not in [x["id"] for x in ob.get("/api/roles").json()["items"]]
    assert ob.put(f"/api/roles/{role['id']}", json={"permissions": ["contacts.read"]}).status_code == 404
    assert ob.delete(f"/api/roles/{role['id']}").status_code == 404
    assert ob.post(f"/api/roles/{role['id']}/members", json={"user_id": str(other["user"])}).status_code == 404
    with pytest.raises(psycopg.Error, match="ccm:invalid"):
        su.execute("UPDATE ccm.memberships SET role = %s WHERE org_id = %s AND user_id = %s",
                   (role["role_key"], other["org"], other["user"]))
    with pytest.raises(psycopg.Error, match="ccm:invalid"):
        su.execute("INSERT INTO ccm.role_permissions(role, permission) VALUES (%s, 'org.delete')", (role["role_key"],))
    with connect("ccm_app") as x, pytest.raises(psycopg.errors.InsufficientPrivilege):
        x.execute("INSERT INTO ccm.role_permissions(role, permission) VALUES (%s, 'contacts.read')", (role["role_key"],))
    # Löschen nur ohne Mitglieder
    r = owner.delete(f"/api/roles/{role['id']}")
    assert r.status_code == 409 and r.json()["error"] == "role_in_use"
    assert owner.post(f"/api/roles/sender/members", json={"user_id": str(m_uid)}).status_code == 200
    assert owner.delete(f"/api/roles/{role['id']}").status_code == 204
    assert su.execute("SELECT count(*) AS n FROM ccm.role_permissions WHERE role = %s", (role["role_key"],)).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action LIKE 'role.%%'", (o["org"],)).fetchone()["n"] >= 3


# =====================================================================================================
# 5  Sicherheit
# =====================================================================================================
def test_security_policy(su, api):
    o, other = new_org(su), new_org(su)
    c = api(o)
    s = c.get("/api/org/security").json()
    assert s["require_mfa"] is True and s["session_hours"] == 12 and s["attachment_policy"] == "scan" and s["block_forwarding"] is True
    assert api(o, "sender").get("/api/org/security").status_code == 403
    c = api(o)                                   # api() setzt die Rolle des Inhabers um – zurück auf owner
    for bad in ({"require_mfa": False}, {"session_hours": 0}, {"session_hours": 721}, {"audit_retention_days": 100},
                {"attachment_policy": "off"}, {"allowed_domains": ["not a domain"]}, {"foo": 1}):
        assert c.put("/api/org/security", json=bad).status_code == 422, bad
    r = c.put("/api/org/security", json={"allowed_domains": ["Example.ORG"], "external_approval": True, "block_forwarding": False,
                                          "audit_retention_days": 730})
    assert r.status_code == 200
    s = r.json()
    assert s["allowed_domains"] == ["example.org"] and s["external_approval"] and s["block_forwarding"] is False
    assert su.execute("SELECT external_forwarding FROM ccm.mail_settings WHERE org_id = %s", (o["org"],)).fetchone()["external_forwarding"]
    c.put("/api/org/security", json={"block_forwarding": True})
    assert not su.execute("SELECT external_forwarding FROM ccm.mail_settings WHERE org_id = %s", (o["org"],)).fetchone()["external_forwarding"]
    # Einladungen nur an erlaubte Domains (Betreiber ausgenommen)
    r = c.post("/api/org/invitations", json={"email": "x@other.test", "role": "sender"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["email"] == "domain_not_allowed"
    assert c.post("/api/org/invitations", json={"email": "x@example.org", "role": "sender"}).status_code == 201
    assert api(other).post("/api/org/invitations", json={"email": "x@other.test", "role": "sender"}).status_code == 201
    # andere Organisation unverändert
    assert api(other).get("/api/org/security").json()["allowed_domains"] == []


def test_session_hours_enforced(su, api):
    o = new_org(su)
    c = api(o)
    assert c.put("/api/org/security", json={"session_hours": 1}).status_code == 200
    assert c.get("/api/features").status_code == 200
    su.execute("UPDATE ccm.sessions SET created_at = now() - interval '61 minutes', last_seen = now() WHERE user_id = %s", (o["user"],))
    assert c.get("/api/features").status_code == 401
    # andere Organisation ohne Richtlinie: unverändert (Standard 720 h Obergrenze, Sitzungs-TTL gilt weiter)
    p = new_org(su)
    cp = api(p)
    su.execute("UPDATE ccm.sessions SET created_at = now() - interval '61 minutes', last_seen = now() WHERE user_id = %s", (p["user"],))
    assert cp.get("/api/features").status_code == 200


def test_attachment_policy(su, api):
    o = new_org(su)
    c = api(o)
    assert c.put("/api/org/security", json={"attachment_policy": "block_risky"}).status_code == 200
    with connect("ccm_app") as x:
        with x.transaction():
            x.execute("SELECT set_config('ccm.org_id', %s, true)", (o["org"],))
            assert x.execute("SELECT ccm.attachment_ext_allowed(%s,'docx') AS r", (o["org"],)).fetchone()["r"] is False
            assert x.execute("SELECT ccm.attachment_ext_allowed(%s,'pdf') AS r", (o["org"],)).fetchone()["r"] is True
    with connect("ccm_app") as x, pytest.raises(psycopg.Error, match="ccm:forbidden"):
        with x.transaction():
            x.execute("SELECT set_config('ccm.org_id', 'someone-else', true)")
            x.execute("SELECT ccm.attachment_ext_allowed(%s,'pdf')", (o["org"],))
    if not PATCH_ATT_POLICY:
        pytest.skip("Upload-Sperre erst mit docs/patches/saas-app-attachment-policy.patch")
    docx = b"PK\x03\x04" + b"\x00" * 200
    r = c.post("/api/attachments", files={"file": ("a.docx", docx, "application/octet-stream")})
    assert r.status_code == 415 and r.json()["error"] == "file_type_blocked_by_policy"
    assert c.post("/api/attachments", files={"file": ("a.pdf", b"%PDF-1.4 test", "application/pdf")}).status_code == 201
    c.put("/api/org/security", json={"attachment_policy": "scan"})
    assert c.post("/api/attachments", files={"file": ("a.docx", docx, "application/octet-stream")}).status_code == 201


# =====================================================================================================
# 6  Aufbewahrung
# =====================================================================================================
def conv(su, o, folder="inbox", age_days=0, trashed_days=None) -> uuid.UUID:
    cid = su.execute("INSERT INTO ccm.conversations(org_id, subject, last_message_at) VALUES (%s,'Alt', now() - make_interval(days => %s)) "
                     "RETURNING conversation_id", (o["org"], age_days)).fetchone()["conversation_id"]
    if folder != "inbox":
        su.execute("UPDATE ccm.conversations SET folder = %s WHERE conversation_id = %s", (folder, cid))
    if trashed_days is not None:
        su.execute("UPDATE ccm.conversations SET trashed_at = now() - make_interval(days => %s) WHERE conversation_id = %s",
                   (trashed_days, cid))
    return cid


def exists(su, cid) -> bool:
    return su.execute("SELECT count(*) AS n FROM ccm.conversations WHERE conversation_id = %s", (cid,)).fetchone()["n"] == 1


def test_retention_settings_validation(su, api):
    o = new_org(su)
    c = api(o)
    r = c.get("/api/org/retention").json()
    assert r["trash_days"] == 30 and r["delete_after"] == "never" and r["legal_hold"] is False
    for bad in ({"trash_days": 0}, {"trash_days": 91}, {"mail_years": 0}, {"delete_after": "burn"}, {"legal_hold": "yes"},
                {"trash_days": 7, "restore_days": 10}):
        assert c.put("/api/org/retention", json=bad).status_code == 422, bad
    assert api(o, "admin").put("/api/org/retention", json={"trash_days": 7}).status_code == 403     # nur Inhaber
    assert api(o, "admin").get("/api/org/retention").status_code == 200
    assert api(o, "sender").get("/api/org/retention").status_code == 403


def test_retention_trash_days_and_legal_hold(su, api):
    a, b = new_org(su), new_org(su)
    ca = api(a)
    assert ca.put("/api/org/retention", json={"trash_days": 7, "restore_days": 7}).status_code == 200
    a_old, a_new, b_old = conv(su, a, "trash", trashed_days=8), conv(su, a, "trash", trashed_days=3), conv(su, b, "trash", trashed_days=8)
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.mailbox_purge_due(500) AS n").fetchone()["n"] >= 1
    assert not exists(su, a_old) and exists(su, a_new) and exists(su, b_old)      # b: Standard 30 Tage
    # legal_hold: nichts endgültig löschen, auch nicht direkt in der Datenbank
    assert ca.put("/api/org/retention", json={"legal_hold": True, "legal_hold_reason": "Rechtsstreit 2026"}).status_code == 200
    held = conv(su, a, "trash", trashed_days=40)
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.mailbox_purge_due(500)")
    assert exists(su, held)
    with pytest.raises(psycopg.Error, match="ccm:legal_hold"):
        su.execute("DELETE FROM ccm.conversations WHERE conversation_id = %s", (held,))
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, body_html, to_addrs, sender_id)
                        VALUES (%s,%s,'conversation','regular','sent','S','<p>B</p>','[]',%s) RETURNING message_id""",
                     (a["org"], a["user"], a["sender"])).fetchone()["message_id"]
    with pytest.raises(psycopg.Error, match="ccm:legal_hold"):
        su.execute("DELETE FROM ccm.messages WHERE message_id = %s", (mid,))
    p = ca.get("/api/org/retention/preview").json()
    assert p["legal_hold"] is True and p["skipped"] is True and p["trash_due"] == 0
    assert ca.put("/api/org/retention", json={"legal_hold": False}).status_code == 200
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.mailbox_purge_due(500)")
    assert not exists(su, held)
    actions = {r["action"] for r in su.execute("SELECT action FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall()}
    assert {"org.retention", "mailbox.purged"} <= actions


def test_retention_worker_archive_delete(su, api, monkeypatch):
    from ccm import w_saas
    a, b = new_org(su), new_org(su)
    ca, cb = api(a), api(b)
    old_a, fresh_a = conv(su, a, age_days=3 * 365), conv(su, a, age_days=10)
    old_b = conv(su, b, age_days=3 * 365)
    camp = su.execute("""INSERT INTO ccm.campaigns(org_id, name, subject, body_html, status, finished_at, created_by)
                         VALUES (%s,'Alt','Betreff','<p>x</p>','sent', now() - interval '2 years', %s) RETURNING campaign_id""",
                      (b["org"], b["user"])).fetchone()["campaign_id"]
    assert ca.put("/api/org/retention", json={"mail_years": 2, "delete_after": "archive"}).status_code == 200
    assert cb.put("/api/org/retention", json={"mail_years": 2, "campaign_years": 1, "delete_after": "delete"}).status_code == 200
    assert ca.get("/api/org/retention/preview").json()["conversations"] == 1
    p = cb.get("/api/org/retention/preview").json()
    assert (p["conversations"], p["campaigns"], p["dry_run"]) == (1, 1, True)
    assert su.execute("SELECT folder FROM ccm.conversations WHERE conversation_id = %s", (old_a,)).fetchone()["folder"] == "inbox"
    before = su.execute("SELECT id, hash FROM ccm.audit ORDER BY id").fetchall()
    with connect("ccm_app") as x, pytest.raises(psycopg.errors.InsufficientPrivilege):
        x.execute("SELECT ccm.retention_round(10)")
    monkeypatch.setattr(w_saas.db, "system", worker_cursor)
    assert w_saas.retention_round(force=True) >= 3
    assert w_saas.retention_round() == 0                                      # gedrosselt
    folder = lambda cid: su.execute("SELECT folder FROM ccm.conversations WHERE conversation_id = %s", (cid,)).fetchone()["folder"]
    assert folder(old_a) == "archive" and folder(fresh_a) == "inbox" and folder(old_b) == "trash"
    k = su.execute("SELECT subject, body_html, name, status FROM ccm.campaigns WHERE campaign_id = %s", (camp,)).fetchone()
    assert (k["subject"], k["body_html"], k["name"], k["status"]) == ("", "", "Alt", "sent")
    assert su.execute("SELECT last_result FROM ccm.org_retention WHERE org_id = %s", (b["org"],)).fetchone()["last_result"]["campaigns"] == 1
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action = 'retention.applied'", (b["org"],)).fetchone()["n"] == 1
    after = {r["id"]: bytes(r["hash"]) for r in su.execute("SELECT id, hash FROM ccm.audit ORDER BY id").fetchall()}
    assert all(after[r["id"]] == bytes(r["hash"]) for r in before)              # Protokollkette unverändert
    # Lauf mit legal_hold überspringt die Organisation
    su.execute("UPDATE ccm.org_retention SET last_run_at = NULL, legal_hold = true WHERE org_id = %s", (a["org"],))
    newer = conv(su, a, age_days=3 * 365)
    w_saas.retention_round(force=True)
    assert folder(newer) == "inbox"


# =====================================================================================================
# 3  Onboarding
# =====================================================================================================
def test_onboarding(su, api):
    o = new_org(su)
    c = api(o)
    st = {s["key"]: s for s in c.get("/api/onboarding").json()["steps"]}
    assert st["sender"]["status"] == "done" and st["domain"]["status"] == "done"        # make_org: verifizierte Absenderdomain
    assert st["contacts"]["status"] == "open" and st["profile"]["status"] == "open"
    contact(su, o["org"], "lan@ext.test")
    su.execute("UPDATE ccm.orgs SET legal_name = 'X GmbH', legal_address = 'Str. 1' WHERE org_id = %s", (o["org"],))
    r = c.patch("/api/onboarding", json={"steps": {"migration": "skipped", "consent_texts": "done"}, "later": ["team"]})
    assert r.status_code == 200
    out = r.json()
    st = {s["key"]: s for s in out["steps"]}
    assert st["contacts"]["status"] == "done" and st["profile"]["status"] == "done" and st["migration"]["status"] == "skipped"
    assert st["team"]["later"] is True and out["later"] == ["team"] and 0 < out["completeness"] < 100
    assert c.patch("/api/onboarding", json={"steps": {"nope": "done"}}).status_code == 422
    assert c.patch("/api/onboarding", json={"steps": {"profile": "maybe"}}).status_code == 422
    v = api(o, "viewer")
    assert v.patch("/api/onboarding", json={"steps": {"profile": "done"}}).status_code == 403
    assert "data" not in v.get("/api/onboarding").json()


# =====================================================================================================
# 7  Abrechnung
# =====================================================================================================
def test_billing_addons_and_invoices(su, api):
    a, b = new_org(su), new_org(su)
    aid = f"extra{uuid.uuid4().hex[:6]}"
    su.execute("SELECT ccm.addon_put(%s, %s::jsonb, %s::jsonb, true, 10, 'ryhpay:price_x')",
               (aid, '{"en": "Extra storage", "de": "Mehr Speicher"}', '{"en": "50 GB"}'))
    ca = api(a)
    items = {x["id"]: x for x in ca.get("/api/billing/addons").json()["items"]}
    assert items[aid] == {"id": aid, "name": "Extra storage", "description": "50 GB", "active": False, "requested": False}
    assert "price_ref" not in str(items)
    assert api(a, "sender").get("/api/billing/addons").status_code == 403
    assert api(a, "admin").post(f"/api/billing/addons/{aid}/request").status_code == 403      # billing.manage nur Inhaber
    ca = api(a)
    r = ca.post(f"/api/billing/addons/{aid}/request")
    assert r.status_code == 201 and r.json()["status"] == "pending"
    assert ca.post(f"/api/billing/addons/{aid}/request").json()["error"] == "request_exists"
    assert ca.post("/api/billing/addons/doesnotexist/request").status_code == 404
    assert next(x for x in ca.get("/api/billing/addons").json()["items"] if x["id"] == aid)["requested"] is True
    assert not next(x for x in api(b).get("/api/billing/addons").json()["items"] if x["id"] == aid)["requested"]
    # ein offener Antrag je Zusatzpaket; Planwechsel weiterhin unabhängig
    su.execute("SELECT ccm.change_request_apply(%s, 'op:test', 'ok')", (r.json()["request_id"],))
    it = next(x for x in ca.get("/api/billing/addons").json()["items"] if x["id"] == aid)
    assert it["active"] is True and it["requested"] is False
    assert ca.post(f"/api/billing/addons/{aid}/request").json()["error"] == "addon_active"
    ev = {x["kind"] for x in su.execute("SELECT kind FROM ccm.billing_events WHERE org_id = %s AND addon_id = %s", (a["org"], aid))}
    assert ev == {"addon_requested", "addon_activated"}
    # Rechnungen: nur Betreiber legt an; Download kurzlebig signiert und nur im eigenen Mandanten
    with connect("ccm_app") as x, pytest.raises(psycopg.errors.InsufficientPrivilege):
        x.execute("SELECT ccm.invoice_upsert('x','y',NULL,'t','paid',NULL,NULL,NULL,NULL,NULL)")
    ref = f"inv_{uuid.uuid4().hex[:8]}"
    su.execute("SELECT ccm.invoice_upsert(%s,%s,'R-2026-1','Dezember 2026','paid','2026-12-01','2026-12-31',now(),NULL,%s)",
               (a["org"], ref, b"%PDF-1.4 rechnung"))
    with pytest.raises(psycopg.Error, match="ccm:conflict"):
        su.execute("SELECT ccm.invoice_upsert(%s,%s,'R','T','paid',NULL,NULL,NULL,NULL,NULL)", (b["org"], ref))
    inv = ca.get("/api/billing/invoices").json()["items"]
    assert len(inv) == 1 and inv[0]["name"] == "Dezember 2026" and inv[0]["status"] == "paid"
    path = inv[0]["download_url"].split("://", 1)[1].split("/", 1)[1]
    r = ca.get("/" + path)
    assert r.status_code == 200 and r.content == b"%PDF-1.4 rechnung" and r.headers["content-type"] == "application/pdf"
    assert ca.get("/" + path.replace("sig=", "sig=0")).status_code == 403
    assert api(b).get("/" + path).status_code == 404
    assert api(b).get("/api/billing/invoices").json()["items"] == []
    assert api(a, "sender").get("/" + path).status_code == 403


# =====================================================================================================
# 8  Support
# =====================================================================================================
def test_support_isolation_and_operator(su, api, opc):
    a, b = new_org(su), new_org(su)
    s1 = as_user(api, a, add_member(su, a["org"], "sender"), "sender")
    s2 = as_user(api, a, add_member(su, a["org"], "sender"), "sender")
    for bad in ({"subject": "", "message": "x"}, {"subject": "x" * 201, "message": "x"}, {"subject": "a\nb", "message": "x"},
                {"subject": "S", "message": "x" * 5001}, {"subject": "S", "message": "m", "attachments": ["x"]},
                {"subject": "S", "message": "m", "context": {"Bad Key": 1}}, {"subject": "S", "message": "m", "page": "http://x"}):
        assert s1.post("/api/support", json=bad).status_code == 422, bad
    r = s1.post("/api/support", json={"subject": "Kampagne hängt", "message": "Seit heute früh.", "context": {"campaign": "abc"},
                                      "page": "/campaigns/abc"})
    assert r.status_code == 201
    tid = r.json()["id"]
    assert [t["id"] for t in s1.get("/api/support").json()["items"]] == [tid]
    assert s2.get("/api/support").json()["items"] == [] and s2.get(f"/api/support/{tid}").status_code == 404
    assert tid in [t["id"] for t in api(a, "admin").get("/api/support").json()["items"]]        # support.read_org
    assert api(b).get(f"/api/support/{tid}").status_code == 404 and api(b).get("/api/support").json()["items"] == []
    assert su.execute("SELECT count(*) AS n FROM ccm.ops_events WHERE component = 'support' AND org_id = %s", (a["org"],)).fetchone()["n"] == 1
    # Betreiber
    assert s1.get("/api/admin/support").status_code == 404
    ro = opc("operator_readonly")
    assert tid in [t["id"] for t in ro.get("/api/admin/support").json()["items"]]
    assert ro.post(f"/api/admin/support/{tid}/reply", json={"message": "Hallo"}).status_code == 403
    op = opc("operator_support")
    t = op.post(f"/api/admin/support/{tid}/reply", json={"message": "Wir prüfen das."}).json()
    assert t["status"] == "answered" and t["replies"][0]["author"] == "operator"
    t = s1.get(f"/api/support/{tid}").json()
    assert t["status"] == "answered" and t["replies"][0]["body"] == "Wir prüfen das."
    assert s1.post(f"/api/support/{tid}/replies", json={"message": "Danke"}).json()["status"] == "open"
    assert op.post(f"/api/admin/support/{tid}/close").json()["status"] == "closed"
    assert s1.post(f"/api/support/{tid}/replies", json={"message": "Noch was"}).status_code == 409


# =====================================================================================================
# 9/10  Systemmeldungen und Betreiber-Übersichten
# =====================================================================================================
def test_notices(su, api, opc):
    a, b = new_org(su), new_org(su)
    op = opc()
    g = op.post("/api/admin/notices", json={"title": f"Wartung {uuid.uuid4().hex[:4]}", "body": "Sonntag 02:00", "severity": "warning"})
    assert g.status_code == 201
    t = op.post("/api/admin/notices", json={"title": "Nur B", "severity": "critical", "org_ids": [b["org"]]}).json()
    assert op.post("/api/admin/notices", json={"title": "X", "severity": "panic"}).status_code == 422
    assert op.post("/api/admin/notices", json={"title": "X", "severity": "info", "org_ids": ["nope-org"]}).status_code == 422
    assert op.post("/api/admin/notices", json={"title": "X", "severity": "info", "evil": 1}).status_code == 422
    assert opc("operator_readonly").post("/api/admin/notices", json={"title": "X", "severity": "info"}).status_code == 403
    ida = {n["id"] for n in api(a, "viewer").get("/api/notices").json()["items"]}
    idb = [n["id"] for n in api(b, "viewer").get("/api/notices").json()["items"]]
    assert g.json()["notice_id"] in ida and t["notice_id"] not in ida
    assert idb[0] == t["notice_id"] and g.json()["notice_id"] in idb                     # kritisch zuerst
    assert op.put(f"/api/admin/notices/{t['notice_id']}", json={"active": False}).status_code == 200
    assert t["notice_id"] not in [n["id"] for n in api(b).get("/api/notices").json()["items"]]
    assert op.delete(f"/api/admin/notices/{g.json()['notice_id']}").status_code == 204
    assert op.delete(f"/api/admin/notices/{g.json()['notice_id']}").status_code == 404
    assert api(a).post("/api/admin/notices", json={"title": "X", "severity": "info"}).status_code == 404


def test_operator_overviews(su, api, opc, monkeypatch):
    from ccm import w_saas
    a = new_org(su)
    tenant = api(a)
    for p in ("/api/admin/quotas", "/api/admin/subscriptions", "/api/admin/domains/overview", "/api/admin/health",
              "/api/admin/notices", "/api/admin/support"):
        r = tenant.get(p)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, p
    op = opc()
    q = {x["org_id"]: x for x in op.get("/api/admin/quotas").json()["items"]}
    assert q[a["org"]]["members"]["used"] == 1 and q[a["org"]]["members"]["cap"] is not None
    s = {x["org_id"]: x for x in op.get("/api/admin/subscriptions").json()["items"]}
    assert s[a["org"]]["plan_id"] == "pilot" and s[a["org"]]["addons"] == []
    d = op.get("/api/admin/domains/overview").json()["items"]
    assert any(x["org_id"] == a["org"] and x["kind"] == "sending" for x in d)
    with monkeypatch.context() as mp:
        mp.setattr(w_saas.db, "system", worker_cursor)
        w_saas.heartbeat_round(force=True)
    h = op.get("/api/admin/health").json()
    comps = {x["component"]: x for x in h["items"]}
    assert comps["database"]["latency_ms"] is not None and f"worker:{w_saas.WORKER}" in comps
    assert comps["mail_infrastructure"]["status"] == "pending" and h["status"] in ("ok", "degraded")
    # MFA-Pflicht wie die übrige Konsole
    su.execute("UPDATE ccm.sessions SET mfa = false WHERE mfa")
    assert op.get("/api/admin/health").json()["error"] == "mfa_required"
