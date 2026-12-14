"""Vertragsabdeckung: jede Operation aus api/ wird von mindestens einem Test aufgerufen (Laufzeitprüfung tests/contract).
Diese Datei deckt die 22 Operationen ab, die bis Vertrag 2.2.0 kein Test aufrief – je Operation Erfolgsfall (die
Laufzeitprüfung validiert die Antwort gegen das Schema) und, wo sinnvoll, fehlendes Recht, ohne Anmeldung, fremder Mandant,
ungültige Eingaben/IDs sowie Tarif-/Freigabeschranken.

Nur isolierte Testdaten (eigene Organisationen je Test, Adressen auf example.org bzw. den Testdomains der Helfer), kein Versand,
keine Netzverbindungen: Mailserver/Mailcow sind nicht konfiguriert (Postfach- und Webmail-Steuerdaten laufen ohne),
Ryh Identity (OIDC) wird für /auth/logout durch eine feste Discovery ersetzt, der KI-Anbieter wird nie aufgerufen.

Gefundene Abweichungen sind als xfail(strict=True) markiert; der Patch liegt jeweils unter docs/patches/coverage-*.patch."""
from __future__ import annotations

import hashlib
import io
import uuid
from datetime import date, timedelta

import pytest

from .conftest import contact, make_org
from .test_campaigns import create as camp_create
from .test_campaigns import mk as camp_org
from .test_campaigns import suppress
from .test_domains import mailbox, new_domain, verify
from .test_saas import make_operator


# ===================================================================================================== Hilfen
@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Kein Mailserver, kein Mailcow, keine Betreiber-Ausnahme ohne MFA; Ratenlimits der App zurücksetzen."""
    from ccm import app as A
    from ccm import imapgw
    from ccm import webmail_sieve as S
    for k in ("MAILCOW_API_URL", "MAILCOW_API_KEY", "CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER", "CCM_IMAP_MASTER_PASS",
              "CCM_SIEVE_HOST", "CCM_ADMIN_ALLOW_NO_MFA", "CCM_AI_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CCM_MAIL_HOST", "mx1.mail.test")
    monkeypatch.setenv("CCM_MAIL_SPF_INCLUDE", "spf.mail.test")
    monkeypatch.setattr(imapgw, "FACTORY", None)
    monkeypatch.setattr(imapgw, "SUBMITTER", None)
    monkeypatch.setattr(S, "CLIENT", None)
    A.LIMIT.hits.clear()


def new_org(su, prefix: str = "cov") -> dict:
    return make_org(su, f"{prefix}-{uuid.uuid4().hex[:10]}")


def member(su, org: str, role: str = "viewer") -> uuid.UUID:
    """Weiteres Mitglied (eigener Benutzer: die Rolle hängt an der Mitgliedschaft, nicht an der Sitzung)."""
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, 'Mitglied') RETURNING user_id""",
                     (f"sub-{uuid.uuid4()}", f"m-{uuid.uuid4().hex[:8]}@example.org")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (org, uid, role))
    return uid


def as_member(api, su, o: dict, role: str):
    uid = member(su, o["org"], "viewer")
    return api({"org": o["org"], "user": uid}, role), uid


@pytest.fixture()
def noperm(su, api):
    """noperm(org) -> TestClient eines Mitglieds mit einer eigenen Rolle ganz ohne Rechte (jede Standardrolle hat contacts.read,
    campaigns.read, inbox.read, mailboxes.read, webmail.use, support.write – die Negativprobe braucht eine leere Rolle)."""
    keys = []

    def make(o: dict):
        key = "c_" + uuid.uuid4().hex
        su.execute("INSERT INTO ccm.custom_roles(org_id, role_key, name) VALUES (%s,%s,%s)", (o["org"], key, f"Leer {key[-8:]}"))
        keys.append(key)
        uid = member(su, o["org"], "viewer")
        return api({"org": o["org"], "user": uid}, key)
    yield make
    for k in keys:
        su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE role = %s", (k,))
        su.execute("DELETE FROM ccm.role_permissions WHERE role = %s", (k,))
        su.execute("DELETE FROM ccm.custom_roles WHERE role_key = %s", (k,))


def anon():
    """Ohne Sitzung (CSRF-Header gesetzt, damit 401 und nicht 403 csrf geprüft wird)."""
    from fastapi.testclient import TestClient
    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-CCM-Request"] = "1"
    return c


def anon_frag():
    """Ohne Sitzung, aber NICHT aufgezeichnet: für 401-Proben auf Operationen aus Fragmenten ohne eigenes security
    (domains/webmail/saas …). tests/contract/spec.py führt diese – anders als tools/apilib.js – als öffentlich zusammen, die
    Laufzeitprüfung hielte 401 dort für undokumentiert. Beleg: test_fragment_ops_401_documented (xfail)."""
    return unrecorded(anon())


def err(r, status: int, code: str | None = None):
    assert r.status_code == status, (r.status_code, r.text)
    if code is not None:
        assert r.json()["error"] == code, r.text


def unrecorded(c):
    """TestClient ohne Aufzeichnung für die Laufzeitprüfung. Nur für xfail-Belege einer Vertragslücke: die Abweichung wird
    dort mit check_exchange ausdrücklich geprüft (statt den strengen Gesamtlauf rot zu färben)."""
    from .contract import recorder
    hooks = c.event_hooks
    c.event_hooks = {"request": list(hooks.get("request", [])),
                     "response": [h for h in hooks.get("response", []) if h is not recorder._record]}
    return c


def contract_issues(r) -> list:
    """Abweichungen einer einzelnen Antwort vom Vertrag (gleiche Prüfung wie tests/contract/test_runtime.py)."""
    from .contract import recorder
    from .contract import spec as S
    from .contract.test_runtime import check_exchange
    sp = S.load()
    if sp is None:
        pytest.skip(S.SKIP_REASON)
    req = r.request
    ex = recorder.Exchange("coverage", req.method, req.url.path, "", req.headers.get("content-type", ""), None, r.status_code,
                           r.headers.get("content-type", ""), r.content, False)
    return check_exchange(sp, ex)[1]


def png() -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 20), (10, 120, 200)).save(b, "PNG")
    return b.getvalue()


# ===================================================================================================== Betrieb, Anmeldung, Sitzung
def test_healthz(api):          # api: setzt CCM_DB_DSN der Testdatenbank (auch wenn dieser Test allein läuft)
    """GET /healthz – öffentlich. Hinweis: steht in IGNORE_PATHS der Laufzeitprüfung und zählt dort nie als genutzt."""
    r = anon().get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}


@pytest.fixture()
def oidc_offline(monkeypatch):
    """Keine Verbindung zu Ryh Identity: feste Discovery statt HTTP-Abruf."""
    from ccm import oidc
    monkeypatch.setenv("CCM_OIDC_ISSUER", "https://id.example.org")
    monkeypatch.setenv("CCM_OIDC_CLIENT_ID", "ccm-test-client")
    monkeypatch.setenv("CCM_PUBLIC_URL", "https://ccmail.example.org")
    monkeypatch.setattr(oidc, "discovery", lambda: {"issuer": "https://id.example.org",
                                                    "end_session_endpoint": "https://id.example.org/oidc/v1/end_session"})


def test_auth_logout(su, api, oidc_offline):
    o = new_org(su)
    c = api(o)
    assert c.get("/api/org").status_code == 200
    tok = c.cookies.get("__Host-ccm")
    th = hashlib.sha256(tok.encode()).digest()
    assert su.execute("SELECT count(*) AS n FROM ccm.sessions WHERE token_hash = %s", (th,)).fetchone()["n"] == 1
    # ohne CSRF-Kopf: abgelehnt, Sitzung bleibt
    r = c.post("/auth/logout", headers={"X-CCM-Request": ""})
    err(r, 403, "csrf")
    assert su.execute("SELECT count(*) AS n FROM ccm.sessions WHERE token_hash = %s", (th,)).fetchone()["n"] == 1
    # Erfolg: Abmelde-URL, Sitzung gelöscht, Cookie entfernt
    r = c.post("/auth/logout")
    assert r.status_code == 200, r.text
    url = r.json()["logout_url"]
    assert url.startswith("https://id.example.org/oidc/v1/end_session?") and "client_id=ccm-test-client" in url
    assert "post_logout_redirect_uri=https%3A%2F%2Fccmail.example.org%2F" in url
    assert "__Host-ccm=" in r.headers.get("set-cookie", "")
    assert su.execute("SELECT count(*) AS n FROM ccm.sessions WHERE token_hash = %s", (th,)).fetchone()["n"] == 0
    # alte Sitzung (Cookie nochmals gesetzt) ist ungültig
    stale = anon()
    stale.cookies.set("__Host-ccm", tok)
    err(stale.get("/api/org"), 401, "unauthenticated")
    # ohne Sitzung bzw. mit unbekanntem Token: öffentlich, 200
    assert anon().post("/auth/logout").json()["logout_url"] == url
    other = anon()
    other.cookies.set("__Host-ccm", "unbekannt")
    assert other.post("/auth/logout").status_code == 200


def test_session_switch_org(su, api):
    a, b, c_ = new_org(su), new_org(su), new_org(su)
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,'viewer','test')", (b["org"], a["user"]))
    cl = api(a)
    assert cl.get("/api/org").json()["org_id"] == a["org"]
    r = cl.post("/api/session/org", json={"org_id": b["org"]})
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["org"]["org_id"] == b["org"] and me["role"] == "viewer" and me["user_id"] == str(a["user"])
    assert {m["org_id"] for m in me["memberships"]} == {a["org"], b["org"]}
    assert "org.settings" not in me["permissions"]
    assert cl.get("/api/org").json()["org_id"] == b["org"]              # Sitzung wirkt in der neuen Organisation
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action = 'session.switch_org'",
                      (b["org"],)).fetchone()["n"] == 1
    # fremde Organisation (keine Mitgliedschaft), unbekannte, leere: 403, Sitzung unverändert
    for bad in (c_["org"], "gibt-es-nicht", ""):
        err(cl.post("/api/session/org", json={"org_id": bad}), 403, "forbidden")
    err(cl.post("/api/session/org", json={}), 403, "forbidden")
    assert cl.get("/api/org").json()["org_id"] == b["org"]
    # beendete Organisation: kein Wechsel
    su.execute("UPDATE ccm.orgs SET status = 'ended' WHERE org_id = %s", (a["org"],))
    err(cl.post("/api/session/org", json={"org_id": a["org"]}), 403, "forbidden")
    # ungültiger Body, ohne CSRF, ohne Anmeldung
    err(cl.post("/api/session/org", content=b"[1]", headers={"Content-Type": "application/json"}), 422, "invalid")
    err(cl.post("/api/session/org", json={"org_id": b["org"]}, headers={"X-CCM-Request": ""}), 403, "csrf")
    err(anon().post("/api/session/org", json={"org_id": b["org"]}), 401, "unauthenticated")


# ===================================================================================================== Organisation, Logo
def test_org_get(su, api, noperm):
    a, b = new_org(su), new_org(su)
    su.execute("UPDATE ccm.orgs SET footer_text = 'Fußzeile A', primary_color = '#112233' WHERE org_id = %s", (a["org"],))
    r = api(a).get("/api/org")
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["org_id"] == a["org"] and o["status"] == "active" and o["plan"] == "pilot"
    assert o["footer_text"] == "Fußzeile A" and o["primary_color"] == "#112233" and o["logo_url"] is None
    assert o["sender"]["from_email"] == f"hallo@notify.{a['org']}.test" and o["sender"]["domain_status"] == "verified"
    assert {"daily_cap", "monthly_cap", "max_attachment_bytes"} <= set(o["limits"])
    # lesen für alle Mitglieder – auch eine Rolle ohne jedes Recht; nie Daten der anderen Organisation
    r = noperm(a).get("/api/org")
    assert r.status_code == 200 and r.json()["org_id"] == a["org"] and "Fußzeile A" == r.json()["footer_text"]
    assert api(b, "viewer").get("/api/org").json()["org_id"] == b["org"]
    err(anon().get("/api/org"), 401, "unauthenticated")


def test_brand_logo_public(su, api):
    a, b = new_org(su), new_org(su)
    c = api(a)
    err(anon().get(f"/brand/{a['org']}/logo.png"), 404, "not_found")             # noch kein Logo
    r = c.put("/api/org/logo", files={"file": ("l.png", png(), "image/png")})
    assert r.status_code == 200 and r.json()["logo_url"].endswith(f"/brand/{a['org']}/logo.png")
    r = anon().get(f"/brand/{a['org']}/logo.png")                                  # öffentlich, ohne Sitzung
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content.startswith(b"\x89PNG\r\n\x1a\n") and r.headers["x-content-type-options"] == "nosniff"
    err(anon().get(f"/brand/{b['org']}/logo.png"), 404, "not_found")             # andere Organisation ohne Logo
    for bad in ("gibt-es-nicht", "x", "a_b", "A" * 41):
        err(anon().get(f"/brand/{bad}/logo.png"), 404, "not_found")
    su.execute("UPDATE ccm.orgs SET status = 'ended' WHERE org_id = %s", (a["org"],))
    err(anon().get(f"/brand/{a['org']}/logo.png"), 404, "not_found")             # beendete Organisation


@pytest.mark.xfail(strict=True, reason="Abweichung: die Middleware app.guard überschreibt Cache-Control des Logos mit no-store; "
                                       "Vertrag: 'unveränderlich zwischengespeichert' (Patch docs/patches/coverage-brand-logo-cache.patch)")
def test_brand_logo_cacheable(su, api):
    a = new_org(su)
    assert api(a).put("/api/org/logo", files={"file": ("l.png", png(), "image/png")}).status_code == 200
    r = anon().get(f"/brand/{a['org']}/logo.png")
    assert r.status_code == 200
    assert "public" in r.headers["cache-control"] and "no-store" not in r.headers["cache-control"]


# ===================================================================================================== Kontakte
def test_contacts_suggest(su, api, noperm):
    a, b = new_org(su), new_org(su)
    k1 = contact(su, a["org"], "lan.nguyen@example.org")
    su.execute("UPDATE ccm.contacts SET first_name = 'Lan', last_name = 'Nguyen' WHERE contact_id = %s", (k1,))
    k2 = contact(su, a["org"], "lara@example.org")
    su.execute("UPDATE ccm.contacts SET first_name = NULL WHERE contact_id = %s", (k2,))
    suppress(su, a["org"], "lara@example.org", scope="all")
    contact(su, b["org"], "lan.fremd@example.org")                                  # gleicher Anfang, andere Organisation
    for i in range(12):
        contact(su, a["org"], f"viel{i:02d}@example.org")
    su.execute("UPDATE ccm.contacts SET first_name = NULL WHERE org_id = %s AND contact_id <> %s", (a["org"], k1))
    c = api(a, "viewer")
    r = c.get("/api/contacts/suggest", params={"q": "la"})
    assert r.status_code == 200, r.text
    items = {i["email"]: i for i in r.json()["items"]}
    assert set(items) == {"lan.nguyen@example.org", "lara@example.org"}
    assert items["lan.nguyen@example.org"] == {"contact_id": str(k1), "email": "lan.nguyen@example.org", "name": "Lan Nguyen",
                                               "suppressed": False}
    assert items["lara@example.org"]["name"] == "lara@example.org" and items["lara@example.org"]["suppressed"] is True
    assert len(c.get("/api/contacts/suggest", params={"q": "viel"}).json()["items"]) == 10      # höchstens 10
    assert c.get("/api/contacts/suggest", params={"q": "fremd"}).json()["items"] == []          # fremder Mandant
    assert [i["email"] for i in api(b).get("/api/contacts/suggest", params={"q": "lan"}).json()["items"]] == ["lan.fremd@example.org"]
    err(c.get("/api/contacts/suggest"), 422, "invalid")                                          # q fehlt
    err(noperm(a).get("/api/contacts/suggest", params={"q": "la"}), 403, "forbidden")
    err(anon().get("/api/contacts/suggest", params={"q": "la"}), 401, "unauthenticated")


@pytest.mark.xfail(strict=True, reason="Abweichung: q ist im Vertrag minLength 1 / maxLength 100, der Server nimmt '' (liefert dann "
                                       "beliebige Kontakte) und überlange Werte an (Patch docs/patches/coverage-contacts-suggest-q.patch)")
def test_contacts_suggest_q_bounds(su, api):
    a = new_org(su)
    contact(su, a["org"], "lan@example.org")
    c = api(a)
    err(c.get("/api/contacts/suggest", params={"q": ""}), 422, "invalid")
    err(c.get("/api/contacts/suggest", params={"q": "l" * 101}), 422, "invalid")


# ===================================================================================================== Posteingang
def inbox_conv(su, o: dict, html: str = '<p>Hallo <img src="https://cdn.example.org/a.png"></p>') -> tuple[str, str, str]:
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (o["org"],))
    cid = su.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, participants, last_from, snippet, message_count)
                        VALUES (%s,'Termin','termin',%s,'Lan','Hallo',2) RETURNING conversation_id""",
                     (o["org"], ["lan@example.org"])).fetchone()["conversation_id"]
    iid = su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, from_email, from_name,
                                                         to_addrs, subject, body_html, body_text, auth, received_at)
                        VALUES (%s,%s,%s,'fetched','lan@example.org','Lan',%s,'Termin',%s,'Hallo   Welt',
                                '{"spf":"pass","dkim":"pass","dmarc":"pass"}', now() - interval '1 hour') RETURNING inbound_id""",
                     (o["org"], cid, uuid.uuid4().hex, '[{"email": "info@example.org", "name": "Info"}]', html)).fetchone()["inbound_id"]
    pend = su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, from_email,
                                                          subject, received_at)
                         VALUES (%s,%s,%s,'pending','lan@example.org','Termin', now()) RETURNING inbound_id""",
                      (o["org"], cid, uuid.uuid4().hex)).fetchone()["inbound_id"]
    return str(cid), str(iid), str(pend)


def test_conversation_get(su, api, noperm):
    a, b = new_org(su), new_org(su)
    cid, iid, pend = inbox_conv(su, a)
    bcid, _, _ = inbox_conv(su, b)
    c = api(a, "viewer")
    r = c.get(f"/api/conversations/{cid}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["conversation_id"] == cid and d["subject"] == "Termin" and d["folder"] == "inbox"
    assert [i["id"] for i in d["items"]] == [iid]                                   # nur abgerufene Mails
    it = d["items"][0]
    assert it["direction"] == "in" and it["from"] == {"email": "lan@example.org", "name": "Lan"}
    assert it["to"] == [{"email": "info@example.org", "name": "Info"}] and it["snippet"] == "Hallo Welt"
    assert it["auth"]["dmarc"] == "pass" and it["status"] is None and it["attachments"] == []
    err(c.get(f"/api/conversations/{bcid}"), 404, "not_found")                      # fremder Mandant
    err(c.get(f"/api/conversations/{uuid.uuid4()}"), 404, "not_found")
    err(c.get("/api/conversations/kein-uuid"), 404, "not_found")
    err(noperm(a).get(f"/api/conversations/{cid}"), 403, "forbidden")
    err(anon().get(f"/api/conversations/{cid}"), 401, "unauthenticated")
    su.execute("UPDATE ccm.orgs SET inbox_enabled = false WHERE org_id = %s", (a["org"],))
    err(c.get(f"/api/conversations/{cid}"), 403, "not_available_yet")             # Posteingang nicht freigeschaltet


def test_inbound_body(su, api, noperm):
    a, b = new_org(su), new_org(su)
    _, iid, pend = inbox_conv(su, a)
    _, biid, _ = inbox_conv(su, b)
    c = api(a, "viewer")
    r = c.get(f"/api/inbound/{iid}/body")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["remote_images_blocked"] == 1 and "cdn.example.org" not in d["html"] and d["text"] == "Hallo   Welt"
    d = c.get(f"/api/inbound/{iid}/body", params={"remote_images": 1}).json()
    assert d["remote_images_blocked"] == 0 and "https://cdn.example.org/a.png" in d["html"]
    err(c.get(f"/api/inbound/{pend}/body"), 404, "not_found")                       # noch nicht abgerufen
    err(c.get(f"/api/inbound/{biid}/body"), 404, "not_found")                       # fremder Mandant
    err(c.get("/api/inbound/123/body"), 404, "not_found")
    err(c.get(f"/api/inbound/{iid}/body", params={"remote_images": "ja"}), 422, "invalid")
    err(noperm(a).get(f"/api/inbound/{iid}/body"), 403, "forbidden")
    err(anon().get(f"/api/inbound/{iid}/body"), 401, "unauthenticated")
    su.execute("UPDATE ccm.orgs SET inbox_enabled = false WHERE org_id = %s", (a["org"],))
    err(c.get(f"/api/inbound/{iid}/body"), 403, "not_available_yet")


# ===================================================================================================== KI
def test_ai_data_processing(su, api, noperm, monkeypatch):
    from ccm import ai as A
    a = new_org(su)
    c = api(a)
    err(c.get("/api/ai/data-processing"), 404, "not_found")                        # KI global aus (Standard)
    monkeypatch.setenv("CCM_AI_ENABLED", "1")
    r = c.get("/api/ai/data-processing")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["version"] == A.DPA_VERSION and d["retention"] == "none" and d["training_on_customer_data"] is False
    assert d["provider"] == "anthropic" and d["document_url"] == "/legal/ai-data-processing" and d["verify"]
    assert noperm(a).get("/api/ai/data-processing").json() == d                   # nur Sitzung nötig, kein Recht
    err(anon().get("/api/ai/data-processing"), 401, "unauthenticated")


# ===================================================================================================== Kampagnen-Ausbau
def test_content_blocks_list(su, api, noperm):
    a, b = camp_org(su, mode="internal_only"), camp_org(su, mode="internal_only")
    ca = api(a)
    made = []
    for body in ({"kind": "text", "name": "Gruß Dezember", "html": "<p>Frohe Feiertage</p>", "variables": {}},
                 {"kind": "footer", "name": "Fußzeile", "html": "<p>Impressum</p>", "variables": {}}):
        r = ca.post("/api/content-blocks", json=body)
        assert r.status_code == 201, r.text
        made.append(r.json())
    assert api(b).post("/api/content-blocks", json={"kind": "text", "name": "Gruß fremd", "html": "<p>x</p>", "variables": {}}).status_code == 201
    v, _ = as_member(api, su, a, "viewer")
    r = v.get("/api/content-blocks")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["next_cursor"] is None and {x["block_id"] for x in d["items"]} == {m["block_id"] for m in made}
    assert [x["name"] for x in d["items"]] == ["Fußzeile", "Gruß Dezember"]          # sortiert nach Art, Name
    assert {"html", "variables", "version"} <= set(d["items"][0])
    assert [x["kind"] for x in v.get("/api/content-blocks", params={"kind": "footer"}).json()["items"]] == ["footer"]
    assert [x["name"] for x in v.get("/api/content-blocks", params={"q": "gruß"}).json()["items"]] == ["Gruß Dezember"]
    assert v.get("/api/content-blocks", params={"q": "fremd"}).json()["items"] == []
    err(v.get("/api/content-blocks", params={"kind": "nope"}), 422, "invalid")
    err(noperm(a).get("/api/content-blocks"), 403, "forbidden")
    err(anon().get("/api/content-blocks"), 401, "unauthenticated")


def test_campaign_archive_get(su, api, noperm):
    a, b = camp_org(su, mode="internal_only"), camp_org(su, mode="internal_only")
    ca = api(a)
    cid = camp_create(ca)["campaign_id"]
    v, _ = as_member(api, su, a, "viewer")
    r = v.get(f"/api/campaigns/{cid}/archive")
    assert r.status_code == 200 and r.json() == {"published": False, "slug": None, "url": None}
    assert ca.put(f"/api/campaigns/{cid}/archive", json={"published": True, "slug": "dezember-news"}).status_code == 200
    d = v.get(f"/api/campaigns/{cid}/archive").json()
    assert d["published"] is True and d["slug"] == "dezember-news" and d["url"].endswith(f"/archive/{a['org']}/dezember-news")
    assert d["published_at"] is not None and d["updated_at"]
    err(api(b).get(f"/api/campaigns/{cid}/archive"), 404, "not_found")            # fremder Mandant
    err(v.get(f"/api/campaigns/{uuid.uuid4()}/archive"), 404, "not_found")
    err(v.get("/api/campaigns/nope/archive"), 404, "not_found")
    err(noperm(a).get(f"/api/campaigns/{cid}/archive"), 403, "forbidden")
    err(anon().get(f"/api/campaigns/{cid}/archive"), 401, "unauthenticated")


def test_campaign_followup_get(su, api, noperm):
    a, b = camp_org(su, mode="internal_only"), camp_org(su, mode="internal_only")
    ca = api(a)
    parent = camp_create(ca)["campaign_id"]
    r = ca.post(f"/api/campaigns/{parent}/followups", json={"audience": "all_received", "delay_days": 3, "name": "Erinnerung"})
    assert r.status_code == 201, r.text
    child = r.json()["campaign_id"]
    v, _ = as_member(api, su, a, "viewer")
    r = v.get(f"/api/campaigns/{child}/followup")
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["campaign_id"] == child and f["parent_id"] == parent and f["audience"] == "all_received" and f["delay_days"] == 3
    assert f["state"] == "draft" and f["name"] == "Erinnerung" and f["due_at"] is None and f["parent_status"] == "draft"
    assert isinstance(f["estimate"], dict)
    err(v.get(f"/api/campaigns/{parent}/followup"), 404, "not_found")             # Elternkampagne ist kein Folgeversand
    err(api(b).get(f"/api/campaigns/{child}/followup"), 404, "not_found")         # fremder Mandant
    err(v.get(f"/api/campaigns/{uuid.uuid4()}/followup"), 404, "not_found")
    err(v.get("/api/campaigns/1/followup"), 404, "not_found")
    err(noperm(a).get(f"/api/campaigns/{child}/followup"), 403, "forbidden")
    err(anon().get(f"/api/campaigns/{child}/followup"), 401, "unauthenticated")


def test_preference_center_settings_get(su, api, noperm):
    a, b = camp_org(su, mode="internal_only"), camp_org(su, mode="internal_only")
    v, _ = as_member(api, su, a, "viewer")
    r = v.get("/api/preference-center/settings")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["enabled"] is False and d["allow_pause"] is True and d["intro"] == {} and d["feature"] is True
    assert api(b).put("/api/preference-center/settings", json={"enabled": True, "intro": {"de": "Willkommen B"}}).status_code == 200
    assert v.get("/api/preference-center/settings").json()["enabled"] is False     # Einstellungen von B wirken nicht in A
    assert api(a).put("/api/preference-center/settings", json={"enabled": True, "intro": {"de": "Hallo  A"}}).status_code == 200
    d = v.get("/api/preference-center/settings").json()
    assert d["enabled"] is True and d["intro"] == {"de": "Hallo A"} and d["updated_at"]
    # Tarif-Schalter aus: wird gemeldet (feature=false), Lesen bleibt möglich
    su.execute("INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by) VALUES (%s,'preference_center',false,'test')",
               (a["org"],))
    assert v.get("/api/preference-center/settings").json()["feature"] is False
    err(noperm(a).get("/api/preference-center/settings"), 403, "forbidden")
    err(anon().get("/api/preference-center/settings"), 401, "unauthenticated")


def test_preference_center_topics_get(su, api, noperm):
    a, b = camp_org(su, mode="internal_only"), camp_org(su, mode="internal_only")
    org = a["org"]
    g1 = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Events') RETURNING group_id", (org,)).fetchone()["group_id"]
    g2 = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Intern') RETURNING group_id", (org,)).fetchone()["group_id"]
    su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Fremdgruppe')", (b["org"],))
    k = contact(su, org, "topic@example.org")
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (org, g2, k))
    assert api(a).put(f"/api/preference-center/topics/{g1}",
                      json={"public_topic": True, "label": {"de": "Veranstaltungen"}, "description": {"de": "Termine"}}).status_code == 200
    v, _ = as_member(api, su, a, "viewer")
    r = v.get("/api/preference-center/topics")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["next_cursor"] is None and [t["group_id"] for t in d["items"]] == [str(g1), str(g2)]    # öffentliche zuerst
    t1, t2 = d["items"]
    assert t1["public_topic"] is True and t1["topic_label"] == {"de": "Veranstaltungen"} and t1["topic_description"] == {"de": "Termine"}
    assert t1["members"] == 0 and t2["public_topic"] is False and t2["members"] == 1 and t2["name"] == "Intern"
    assert "Fremdgruppe" not in [t["name"] for t in d["items"]]
    err(noperm(a).get("/api/preference-center/topics"), 403, "forbidden")
    err(anon().get("/api/preference-center/topics"), 401, "unauthenticated")


# ===================================================================================================== Business-Mail (Domains/Postfächer)
class MailEnv:
    """Organisation mit verifizierter Domain, persönlichem Postfach des Inhabers und gemeinsamem Postfach – ohne Mailcow."""

    def __init__(self, api, su):
        self.o = new_org(su, "covm")
        self.c = api(self.o)
        self.dom = new_domain(self.c)
        verify(su, self.dom["domain_id"], synced=True)
        self.personal = mailbox(self.c, self.dom["domain_id"], "anna", "personal", self.o["user"])
        self.shared = mailbox(self.c, self.dom["domain_id"], "office")
        su.execute("UPDATE ccm.mailboxes SET mailcow_synced_at = now(), sync_state = 'synced' WHERE org_id = %s", (self.o["org"],))
        self.pid, self.sid = self.personal["mailbox_id"], self.shared["mailbox_id"]


def test_mail_settings_get(su, api, noperm):
    a, b = new_org(su), new_org(su)
    v, _ = as_member(api, su, a, "viewer")
    r = v.get("/api/mail/settings")                                                  # ohne Mailserver lesbar
    assert r.status_code == 200 and r.json() == {"external_forwarding": False, "updated_at": None}
    assert api(b).patch("/api/mail/settings", json={"external_forwarding": True}).status_code == 200
    assert v.get("/api/mail/settings").json()["external_forwarding"] is False       # fremder Mandant wirkt nicht
    assert api(a).patch("/api/mail/settings", json={"external_forwarding": True}).status_code == 200
    d = v.get("/api/mail/settings").json()
    assert d["external_forwarding"] is True and d["updated_at"]
    err(noperm(a).get("/api/mail/settings"), 403, "forbidden")
    err(anon_frag().get("/api/mail/settings"), 401, "unauthenticated")


def test_mailbox_members_list(su, api, noperm):
    e, other = MailEnv(api, su), MailEnv(api, su)
    org = e.o["org"]
    bob = member(su, org, "sender")
    assert e.c.put(f"/api/mail/mailboxes/{e.sid}/members/{bob}", json={"can_read": True, "can_send_as": True}).status_code == 200
    v, vid = as_member(api, su, e.o, "viewer")
    r = v.get(f"/api/mail/mailboxes/{e.sid}/members")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["next_cursor"] is None and len(d["items"]) == 1
    m = d["items"][0]
    assert m["user_id"] == str(bob) and (m["can_read"], m["can_send_as"], m["can_manage"]) == (True, True, False)
    assert m["display_name"] == "Mitglied" and m["email"].endswith("@example.org") and m["member_status"] == "active"
    err(v.get(f"/api/mail/mailboxes/{e.pid}/members"), 422, "not_shared")          # persönliches Postfach
    err(v.get(f"/api/mail/mailboxes/{other.sid}/members"), 404, "not_found")       # fremder Mandant
    err(v.get(f"/api/mail/mailboxes/{uuid.uuid4()}/members"), 404, "not_found")
    err(v.get("/api/mail/mailboxes/abc/members"), 404, "not_found")
    err(noperm(e.o).get(f"/api/mail/mailboxes/{e.sid}/members"), 403, "forbidden")
    err(anon_frag().get(f"/api/mail/mailboxes/{e.sid}/members"), 401, "unauthenticated")


def test_mailbox_member_delete(su, api, noperm):
    e, other = MailEnv(api, su), MailEnv(api, su)
    org = e.o["org"]
    bob, carl = member(su, org, "sender"), member(su, org, "sender")
    assert e.c.put(f"/api/mail/mailboxes/{e.sid}/members/{bob}", json={"can_read": True, "can_manage": True}).status_code == 200
    assert e.c.put(f"/api/mail/mailboxes/{e.sid}/members/{carl}", json={"can_read": True}).status_code == 200
    ap = su.execute("""INSERT INTO ccm.mail_app_passwords(org_id, mailbox_id, user_id, name, protocols)
                       VALUES (%s,%s,%s,'Telefon',ARRAY['imap']) RETURNING app_password_id""", (org, e.sid, carl)).fetchone()["app_password_id"]
    # ohne Verwaltungsrecht am Postfach (Mitglied ohne manage, Viewer ohne mailboxes.manage): 403, nichts entfernt
    carl_c = api({"org": org, "user": carl}, "sender")
    err(carl_c.delete(f"/api/mail/mailboxes/{e.sid}/members/{bob}"), 403, "forbidden")
    v, _ = as_member(api, su, e.o, "viewer")
    err(v.delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}"), 403, "forbidden")
    err(noperm(e.o).delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}"), 403, "forbidden")
    err(anon_frag().delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}"), 401, "unauthenticated")
    err(e.c.delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}", headers={"X-CCM-Request": ""}), 403, "csrf")
    # fremder Mandant: das Postfach von A ist für B unsichtbar
    err(other.c.delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}"), 404, "not_found")
    assert su.execute("SELECT count(*) AS n FROM ccm.mailbox_members WHERE mailbox_id = %s", (e.sid,)).fetchone()["n"] == 2
    # Erfolg: Mitglied mit manage entfernt carl; dessen App-Passwörter für dieses Postfach werden widerrufen
    bob_c = api({"org": org, "user": bob}, "sender")
    r = bob_c.delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}")
    assert r.status_code == 204 and r.content == b""
    assert [x["user_id"] for x in e.c.get(f"/api/mail/mailboxes/{e.sid}/members").json()["items"]] == [str(bob)]
    assert su.execute("SELECT revoked_at FROM ccm.mail_app_passwords WHERE app_password_id = %s", (ap,)).fetchone()["revoked_at"]
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action = 'mailbox.member_removed'",
                      (org,)).fetchone()["n"] == 1
    # erneut bzw. unbekannt: 404; ungültige IDs: 404
    err(e.c.delete(f"/api/mail/mailboxes/{e.sid}/members/{carl}"), 404, "not_found")
    err(e.c.delete(f"/api/mail/mailboxes/{e.sid}/members/{uuid.uuid4()}"), 404, "not_found")
    err(e.c.delete(f"/api/mail/mailboxes/{uuid.uuid4()}/members/{bob}"), 404, "not_found")
    err(e.c.delete(f"/api/mail/mailboxes/{e.sid}/members/nein"), 404, "not_found")
    # Admin (mailboxes.manage) darf auch ohne eigene Mitgliedschaft
    r = e.c.delete(f"/api/mail/mailboxes/{e.sid}/members/{bob}")
    assert r.status_code == 204 and e.c.get(f"/api/mail/mailboxes/{e.sid}/members").json()["items"] == []


@pytest.mark.xfail(strict=True, reason="Vertragslücke: PUT/DELETE /api/mail/mailboxes/{id}/members/{user_id} liefern auf persönlichen "
                                       "Postfächern 422 not_shared, dokumentiert ist das nur bei GET …/members "
                                       "(Patch docs/patches/coverage-mailbox-members-not-shared.patch)")
def test_mailbox_member_not_shared_documented(su, api):
    e = MailEnv(api, su)
    c = unrecorded(e.c)
    bob = member(su, e.o["org"], "sender")
    r = c.delete(f"/api/mail/mailboxes/{e.pid}/members/{bob}")
    err(r, 422, "not_shared")
    p = c.put(f"/api/mail/mailboxes/{e.pid}/members/{bob}", json={"can_read": True})
    err(p, 422, "not_shared")
    assert contract_issues(r) == [] and contract_issues(p) == []


# ===================================================================================================== Webmail: Abwesenheit, Weiterleitung, Absender
WEBMAIL_SIEVE = ("vacation", "forwarding", "senders")


def test_webmail_sieve_reads(su, api, noperm):
    """GET …/vacation, …/forwarding, …/senders: Standardwerte, gespeicherte Werte, Rechte je Postfach, Mandantentrennung.
    Ohne Mailserver (kein CCM_IMAP_*): reine Steuerdaten – 200 statt 503 mail_infrastructure_pending, sync_state zeigt es."""
    e, other = MailEnv(api, su), MailEnv(api, su)
    org = e.o["org"]
    base = f"/api/webmail/mailboxes/{e.pid}"
    # Standard (noch keine Sieve-Zeile)
    d = {k: e.c.get(f"{base}/{k}") for k in WEBMAIL_SIEVE}
    assert all(r.status_code == 200 for r in d.values()), {k: r.text for k, r in d.items()}
    assert d["vacation"].json()["vacation"] == {"enabled": False} and d["vacation"].json()["sync"]["version"] == 0
    assert d["forwarding"].json()["forwarding"] == {"enabled": False, "target": None, "keep_copy": True, "target_status": None}
    assert d["forwarding"].json()["mailbox_forward_active"] is False
    assert d["senders"].json()["senders"] == {"block": [], "allow": []}
    assert d["vacation"].headers["cache-control"].startswith("no-store")
    # gespeicherte Werte (PUT als Inhaber) kommen zurück, Abgleich wartet auf den Mailserver
    ends = (date.today() + timedelta(days=10)).isoformat()
    vac = {"enabled": True, "subject": "Urlaub", "message": "Bin weg", "ends": ends}
    assert e.c.put(f"{base}/vacation", json=vac).status_code == 200
    assert e.c.put(f"{base}/forwarding", json={"enabled": True, "target": e.shared["address"], "keep_copy": False}).status_code == 200
    assert e.c.put(f"{base}/senders", json={"block": ["spam@bad.example.org", "@evil.example.org"], "allow": []}).status_code == 200
    v = e.c.get(f"{base}/vacation").json()
    assert {k: v["vacation"][k] for k in vac} == vac and v["vacation"]["days"] == 7
    assert v["sync"]["sync_state"] == "pending_infrastructure" and v["sync"]["version"] >= 1
    f = e.c.get(f"{base}/forwarding").json()["forwarding"]
    assert f == {"enabled": True, "target": e.shared["address"], "keep_copy": False, "target_status": "confirmed"}
    assert e.c.get(f"{base}/senders").json()["senders"] == {"block": ["spam@bad.example.org", "@evil.example.org"], "allow": []}
    # gemeinsames Postfach: Mitglied mit Leserecht darf lesen, Nichtmitglied nicht
    bob = member(su, org, "sender")
    assert e.c.put(f"/api/mail/mailboxes/{e.sid}/members/{bob}", json={"can_read": True}).status_code == 200
    bob_c = api({"org": org, "user": bob}, "sender")
    v_c, _ = as_member(api, su, e.o, "viewer")
    np = noperm(e.o)
    for k in WEBMAIL_SIEVE:
        assert bob_c.get(f"/api/webmail/mailboxes/{e.sid}/{k}").status_code == 200, k
        err(bob_c.get(f"{base}/{k}"), 403, "forbidden")                               # fremdes persönliches Postfach
        err(v_c.get(f"/api/webmail/mailboxes/{e.sid}/{k}"), 403, "forbidden")        # kein Mitglied
        err(e.c.get(f"/api/webmail/mailboxes/{other.pid}/{k}"), 404, "not_found")    # fremder Mandant
        err(e.c.get(f"/api/webmail/mailboxes/{uuid.uuid4()}/{k}"), 404, "not_found")
        err(e.c.get(f"/api/webmail/mailboxes/xyz/{k}"), 404, "not_found")
        err(np.get(f"{base}/{k}"), 403, "forbidden")                                  # ohne webmail.use
        err(anon_frag().get(f"{base}/{k}"), 401, "unauthenticated")
    # fremder Mandant sieht nie die Werte von A
    o_vac = other.c.get(f"/api/webmail/mailboxes/{other.pid}/vacation").json()["vacation"]
    assert o_vac == {"enabled": False}


# ===================================================================================================== Support
def _ticket(c, subject: str = "Kampagne hängt") -> str:
    r = c.post("/api/support", json={"subject": subject, "message": "Seit heute früh.", "page": "/campaigns"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_support_close(su, api, noperm):
    a, b = new_org(su), new_org(su)
    s1, _ = as_member(api, su, a, "sender")
    s2, _ = as_member(api, su, a, "sender")
    tid = _ticket(s1)
    tid2 = _ticket(s1, "Zweites Anliegen")
    # fremdes Ticket (ohne support.read_org), fremder Mandant, ohne Recht, ohne Anmeldung, ungültige IDs
    err(s2.post(f"/api/support/{tid}/close"), 404, "not_found")
    err(api(b).post(f"/api/support/{tid}/close"), 404, "not_found")
    err(noperm(a).post(f"/api/support/{tid}/close"), 403, "forbidden")
    err(anon_frag().post(f"/api/support/{tid}/close"), 401, "unauthenticated")
    err(s1.post(f"/api/support/{tid}/close", headers={"X-CCM-Request": ""}), 403, "csrf")
    err(s1.post(f"/api/support/{uuid.uuid4()}/close"), 404, "not_found")
    err(s1.post("/api/support/1/close"), 404, "not_found")
    assert su.execute("SELECT status FROM ccm.support_tickets WHERE ticket_id = %s", (tid,)).fetchone()["status"] == "open"
    # Erfolg (eigenes Ticket)
    r = s1.post(f"/api/support/{tid}/close")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["id"] == tid and t["status"] == "closed" and t["mine"] is True and t["message"] == "Seit heute früh." and t["replies"] == []
    assert su.execute("SELECT closed_at FROM ccm.support_tickets WHERE ticket_id = %s", (tid,)).fetchone()["closed_at"]
    assert s1.post(f"/api/support/{tid}/close").json()["status"] == "closed"            # wiederholt: bleibt geschlossen
    err(s1.post(f"/api/support/{tid}/replies", json={"message": "Noch was"}), 409, "request_closed")
    # Inhaber (support.read_org) darf Tickets anderer Mitglieder schließen
    r = api(a).post(f"/api/support/{tid2}/close")
    assert r.status_code == 200 and r.json()["status"] == "closed" and r.json()["mine"] is False


def test_admin_support_ticket(su, api):
    a, home = new_org(su), new_org(su)
    s1, _ = as_member(api, su, a, "sender")
    tid = _ticket(s1)
    assert s1.post(f"/api/support/{tid}/replies", json={"message": "Nachtrag"}).status_code == 201
    # Betreiber (nur lesend, MFA) sieht das Ticket mit Antworten
    op = api(home, "viewer")
    make_operator(su, home, "operator_readonly")
    r = op.get(f"/api/admin/support/{tid}")
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["id"] == tid and t["org_id"] == a["org"] and t["subject"] == "Kampagne hängt" and t["status"] == "open"
    assert [x["body"] for x in t["replies"]] == ["Nachtrag"] and t["replies"][0]["author"] == "user"
    assert su.execute("""SELECT count(*) AS n FROM ccm.audit WHERE org_id = %s AND action = 'support.replied'""",
                      (a["org"],)).fetchone()["n"] == 1
    err(op.get(f"/api/admin/support/{uuid.uuid4()}"), 404, "not_found")
    err(op.get("/api/admin/support/kein-ticket"), 404, "not_found")
    # Mandantensitzung (auch Inhaber derselben Organisation) und ohne Anmeldung: Konsole unsichtbar (404)
    err(api(a).get(f"/api/admin/support/{tid}"), 404, "not_found")
    err(s1.get(f"/api/admin/support/{tid}"), 404, "not_found")
    err(anon().get(f"/api/admin/support/{tid}"), 404, "not_found")
    # Betreiber ohne MFA-Anmeldung
    su.execute("UPDATE ccm.sessions SET mfa = false WHERE user_id = %s", (home["user"],))
    err(op.get(f"/api/admin/support/{tid}"), 403, "mfa_required")


# ===================================================================================================== Werkzeug der Vertragsprüfung
@pytest.mark.xfail(strict=True, reason="Prüfwerkzeug: tests/contract/spec.py setzt Operationen aus Fragmenten ohne eigenes 'security' "
                                       "(domains, webmail, saas, org, contacts …) auf security: [] (öffentlich), tools/apilib.js (Bündel) dagegen "
                                       "auf die Sitzungspflicht des Kerns – 401 unauthenticated gilt dadurch als undokumentiert "
                                       "(Patch docs/patches/coverage-contract-spec-security.patch)")
def test_fragment_ops_401_documented(su, api):
    e = MailEnv(api, su)
    s1, _ = as_member(api, su, e.o, "sender")
    tid = _ticket(s1)
    c = anon_frag()
    calls = [c.get("/api/mail/settings"), c.get(f"/api/mail/mailboxes/{e.sid}/members"),
             c.delete(f"/api/mail/mailboxes/{e.sid}/members/{e.o['user']}"), c.post(f"/api/support/{tid}/close")]
    calls += [c.get(f"/api/webmail/mailboxes/{e.pid}/{k}") for k in WEBMAIL_SIEVE]
    for r in calls:
        err(r, 401, "unauthenticated")
    assert [(r.request.method, r.request.url.path, contract_issues(r)) for r in calls if contract_issues(r)] == []
