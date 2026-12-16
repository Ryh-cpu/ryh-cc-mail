"""OAuth2-Anmeldung bei der Umzugsquelle (ab 2.13.0). Google/Microsoft sind hier simuliert (httpx.MockTransport) – kein Nachweis
der echten Anbindung; der echte Test folgt mit den Zugangsdaten der Betreiber-Anwendung."""
from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from .test_contract_coverage import anon
from .test_migration import Env, _env, job, mailbox, preflight, project  # noqa: F401  (_env: autouse-Fixture)


def _idt(email: str) -> str:
    p = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=").decode()
    return f"e30.{p}.sig"


@pytest.fixture
def provider(monkeypatch):
    from ccm import migrate_imap as M
    for k in ("CCM_MIGRATION_MS_CLIENT_ID", "CCM_MIGRATION_GOOGLE_CLIENT_ID"):
        monkeypatch.setenv(k, "client-test")
    for k in ("CCM_MIGRATION_MS_CLIENT_SECRET", "CCM_MIGRATION_GOOGLE_CLIENT_SECRET"):
        monkeypatch.setenv(k, "secret-test")
    st = {"calls": [], "email": "lan@old-provider.test"}

    def h(req: httpx.Request):
        body = parse_qs(req.content.decode())
        st["calls"].append({"url": str(req.url), "body": {k: v[0] for k, v in body.items()}})
        if body["grant_type"][0] == "authorization_code":
            return httpx.Response(200, json={"refresh_token": "rt-secret", "access_token": "x", "id_token": _idt(st["email"])})
        return httpx.Response(200, json={"access_token": "at-123", "expires_in": 3600})
    monkeypatch.setattr(M, "OAUTH_TRANSPORT", httpx.MockTransport(h))
    return st


def _start(c, jid) -> dict:
    r = c.post(f"/api/migration/jobs/{jid}/oauth/start")
    assert r.status_code == 200, r.text
    d = r.json()
    q = parse_qs(urlparse(d["authorize_url"]).query)
    return {k: v[0] for k, v in q.items()}


def test_oauth_microsoft_connect_and_copy(api, orgs, su, monkeypatch, provider):
    o = orgs[0]
    c = api(o)
    env = Env(monkeypatch)
    m = project(c, "microsoft", None)
    assert m["auth_method"] == "oauth2" and m["oauth_available"] is True
    jid = job(c, m["project_id"], mailbox(su, o["org"]), password=None)["job_id"]
    q = _start(c, jid)
    assert q["client_id"] == "client-test" and q["code_challenge_method"] == "S256" and q["login_hint"] == "lan@old-provider.test"
    assert "IMAP.AccessAsUser.All" in q["scope"] and q["redirect_uri"].endswith("/api/migration/oauth/callback")
    a = anon()
    r = a.get(f"/api/migration/oauth/callback?state={q['state']}&code=abc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith(f"/migration?job={jid}&oauth=connected")
    tok = provider["calls"][-1]
    assert tok["url"].startswith("https://login.microsoftonline.com/common/") and tok["body"]["code_verifier"]
    assert c.get(f"/api/migration/jobs/{jid}").json()["credentials"]["present"] is True
    # Refresh-Token nie im Klartext in der Datenbank
    raw = su.execute("SELECT cred_enc FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()["cred_enc"]
    assert b"rt-secret" not in bytes(raw)
    # state ist einmalig
    r = a.get(f"/api/migration/oauth/callback?state={q['state']}&code=abc", follow_redirects=False)
    assert r.headers["location"].endswith("/migration?oauth=expired")
    # Worker meldet sich mit frischem Zugriffstoken an
    env.src.add_folder("INBOX")
    preflight(c, su, o["org"], jid)
    assert env.logins[-1][2] == "at-123" and provider["calls"][-1]["body"]["grant_type"] == "refresh_token"


def test_oauth_denied_mismatch_and_guards(api, orgs, su, monkeypatch, provider):
    o = orgs[0]
    c = api(o)
    g = project(c, "google", None, auth_method="oauth2")
    jid = job(c, g["project_id"], mailbox(su, o["org"]), password=None)["job_id"]
    a = anon()
    q = _start(c, jid)
    assert q["access_type"] == "offline" and q["scope"].startswith("https://mail.google.com/")
    r = a.get(f"/api/migration/oauth/callback?state={q['state']}&error=access_denied", follow_redirects=False)
    assert r.headers["location"].endswith("oauth=denied")
    provider["email"] = "someone-else@gmail.com"
    q = _start(c, jid)
    r = a.get(f"/api/migration/oauth/callback?state={q['state']}&code=abc", follow_redirects=False)
    assert r.headers["location"].endswith("oauth=account_mismatch")
    assert c.get(f"/api/migration/jobs/{jid}").json()["credentials"]["present"] is False
    assert a.get("/api/migration/oauth/callback?state=unknown&code=x", follow_redirects=False).headers["location"] \
        .endswith("oauth=expired")
    # Passwort-Projekt: kein OAuth
    pw = project(c)
    pj = job(c, pw["project_id"], mailbox(su, o["org"]))["job_id"]
    r = c.post(f"/api/migration/jobs/{pj}/oauth/start")
    assert (r.status_code, r.json()["error"]) == (409, "invalid_state")
