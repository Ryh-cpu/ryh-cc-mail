"""Eigenständige Anmeldung (2.10.0): Systemversand der Einladungen und Konto-Anlage in der eigenen Zitadel-Instanz.

Externe Dienste (Resend, Zitadel) sind hier simuliert (httpx.MockTransport) – das ist KEIN Nachweis der echten Anbindung;
den liefert deploy/auth/setup.sh + der Ende-zu-Ende-Test in INBETRIEBNAHME A0 auf dem Server.
"""
from __future__ import annotations

import json

import httpx
import pytest

from ccm import sysmail, zitadel_users
from .conftest import make_org

ENV = {"CCM_SYSTEM_RESEND_KEY": "re_test_system", "CCM_ZITADEL_API": "http://zitadel:8080", "CCM_ZITADEL_HOST": "auth.test",
       "CCM_ZITADEL_PAT": "pat-test", "CCM_ZITADEL_ORG_ID": "org-z"}


@pytest.fixture
def fake(monkeypatch):
    calls = {"resend": [], "zitadel": []}
    state = {"existing": set(), "zitadel_status": 200}

    def resend_h(req: httpx.Request):
        calls["resend"].append({"headers": dict(req.headers), "body": json.loads(req.content)})
        return httpx.Response(200, json={"id": "em_1"})

    def zitadel_h(req: httpx.Request):
        body = json.loads(req.content or b"{}")
        calls["zitadel"].append({"path": req.url.path, "headers": dict(req.headers), "body": body})
        if state["zitadel_status"] != 200:
            return httpx.Response(state["zitadel_status"], json={"message": "x"})
        if req.url.path == "/v2/users":
            em = body["queries"][0]["emailQuery"]["emailAddress"]
            return httpx.Response(200, json={"result": [{"userId": "u-old"}] if em in state["existing"] else []})
        if req.method == "PUT" and req.url.path.startswith("/v2/users/human/"):
            return httpx.Response(200, json={})
        if req.url.path == "/management/v1/users/human/_import":
            return httpx.Response(200, json={"userId": "u-new"})
        return httpx.Response(404)

    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sysmail, "_transport", httpx.MockTransport(resend_h))
    monkeypatch.setattr(zitadel_users, "_transport", httpx.MockTransport(zitadel_h))
    return calls, state


def test_invitation_without_configuration_keeps_share_link(su, api, monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    o = make_org(su, "auth-a")
    c = api(o)
    r = c.post("/api/org/invitations", json={"email": "neu@auth-a.test", "role": "sender"})
    assert r.status_code == 201, r.text
    j = r.json()
    assert j["delivery"] == "share_link" and j["invite_url"].startswith("https://")
    assert j["system_delivery"] == {"mail": "not_configured", "account": "not_configured", "language": "en"}
    assert c.post("/api/org/invitations", json={"email": "x@auth-a.test", "role": "sender", "language": "fr"}).status_code == 422


def test_invitation_sends_system_mail_and_creates_account(su, api, fake):
    calls, state = fake
    o = make_org(su, "auth-b")
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked', default_locale = 'vi' WHERE org_id = 'auth-b'")   # Kundenversand gesperrt
    c = api(o)
    before = su.execute("SELECT count(*) AS n FROM ccm.messages WHERE org_id = 'auth-b'").fetchone()["n"]
    r = c.post("/api/org/invitations", json={"email": "Lan@Auth-B.test", "role": "admin"})
    assert r.status_code == 201, r.text
    sd = r.json()["system_delivery"]
    assert sd == {"mail": "sent", "account": "created", "language": "vi"}
    # System-Absender, eigener Schlüssel, Systemstrom; Inhalt mit Link, vietnamesisch
    m = calls["resend"][0]
    assert m["headers"]["authorization"] == "Bearer re_test_system"
    assert m["body"]["from"] == "RyhCC Mail <noreply@system.ccmail.beryh.com>"
    assert m["body"]["to"] == ["lan@auth-b.test"] and m["body"]["tags"] == [{"name": "stream", "value": "system"}]
    assert "Lời mời" in m["body"]["subject"] and r.json()["invite_url"] in m["body"]["text"]
    assert "idempotency-key" in m["headers"]
    # Konto: unbestätigt, ohne Passwort, im Mandanten der Instanz, Instanz über Host-Kopf; vi → en (Zitadel ohne vi)
    imp = [x for x in calls["zitadel"] if x["path"].endswith("_import")][0]
    assert imp["body"]["email"] == {"email": "lan@auth-b.test", "isEmailVerified": False}
    assert "password" not in imp["body"] and imp["body"]["profile"]["preferredLanguage"] == "en"
    assert imp["headers"]["host"] == "auth.test" and imp["headers"]["x-zitadel-orgid"] == "org-z"
    # nicht über den Kundenversand: keine Nachricht, kein Kontingentverbrauch
    assert su.execute("SELECT count(*) AS n FROM ccm.messages WHERE org_id = 'auth-b'").fetchone()["n"] == before
    acts = su.execute("SELECT details FROM ccm.audit WHERE org_id = 'auth-b' AND action = 'invite.system_delivery'").fetchall()
    assert acts and acts[0]["details"]["mail"] == "sent" and "lan@" not in json.dumps(acts[0]["details"])

    # Erneuern: neues Token, erneuter Versand; vorhandenes Konto wird nicht angelegt, nicht geändert, nicht verknüpft
    state["existing"].add("lan@auth-b.test")
    inv = r.json()["invitation_id"]
    r2 = c.post(f"/api/org/invitations/{inv}/renew")
    assert r2.status_code == 200, r2.text
    assert r2.json()["system_delivery"]["account"] == "exists" and r2.json()["system_delivery"]["mail"] == "sent"
    assert len([x for x in calls["zitadel"] if x["path"].endswith("_import")]) == 1
    assert calls["resend"][1]["body"]["text"].count(r2.json()["invite_url"]) == 1


def test_explicit_language_and_failures_do_not_break_invitation(su, api, fake):
    calls, state = fake
    o = make_org(su, "auth-c")
    c = api(o)
    state["zitadel_status"] = 500
    r = c.post("/api/org/invitations", json={"email": "an@auth-c.test", "role": "viewer", "language": "de"})
    assert r.status_code == 201, r.text
    assert r.json()["system_delivery"] == {"mail": "sent", "account": "failed", "language": "de"}
    assert calls["resend"][0]["body"]["subject"].startswith("Einladung zu")


def test_messages_all_languages():
    for lang in sysmail.LANGS:
        m = sysmail.invitation_message(lang, "SheSlays <b>", "owner", "https://ccmail.beryh.com/auth/login?invite=abc")
        assert "https://ccmail.beryh.com/auth/login?invite=abc" in m["text"]
        assert "&lt;b&gt;" in m["html"] and "<b>" not in m["html"]
        assert "SheSlays" in m["subject"]
    assert sysmail.pick_lang(None, "vi") == "vi" and sysmail.pick_lang("de", "vi") == "de" and sysmail.pick_lang(None, None) == "en"


def test_profile_name_and_progress(su, api, fake):
    calls, _ = fake
    o = make_org(su, "auth-d")
    c = api(o)
    ob = c.get("/api/onboarding").json()
    assert ob["personal"]["completeness"] == 0 and 0 <= ob["overall_completeness"] < 100
    assert c.put("/api/me/profile", json={"given_name": "Lan", "family_name": "<b>"}).status_code == 422
    assert c.put("/api/me/profile", json={"given_name": "", "family_name": "Nguyen"}).status_code == 422
    # Benutzer aus fremdem Issuer (make_org): nur lokal, Anmeldung unberührt
    r = c.put("/api/me/profile", json={"given_name": " Lan ", "family_name": "Nguyễn"})
    assert r.status_code == 200 and r.json() == {"ok": True, "display_name": "Lan Nguyễn", "identity": "not_configured"}
    assert not [x for x in calls["zitadel"] if x["path"].startswith("/v2/users/human/")]
    ob = c.get("/api/onboarding").json()
    assert {s["key"]: s["status"] for s in ob["personal"]["steps"]} == {"name": "done", "signature": "open"}
    assert ob["personal"]["completeness"] == 50
    assert su.execute("SELECT display_name FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()["display_name"] == "Lan Nguyễn"


def test_profile_name_updates_own_identity(su, api, fake, monkeypatch):
    calls, _ = fake
    monkeypatch.setenv("CCM_OIDC_ISSUER", "https://id.test")      # Benutzer aus make_org gehört zur eigenen Anmeldung
    o = make_org(su, "auth-e")
    sub = su.execute("SELECT identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()["identity_subject"]
    r = api(o).put("/api/me/profile", json={"given_name": "Lars", "family_name": "K"})
    assert r.json()["identity"] == "updated"
    up = [x for x in calls["zitadel"] if x["path"] == f"/v2/users/human/{sub}"][0]
    assert up["body"] == {"profile": {"givenName": "Lars", "familyName": "K", "displayName": "Lars K"}}
