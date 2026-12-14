"""Rauchtest der HTTP-Schicht: Sitzung, Mandantentrennung über die API, CSRF."""


def test_me_and_isolation(api, orgs):
    a, b = orgs
    ca, cb = api(a), api(b)
    me = ca.get("/api/me").json()
    assert me["org"]["org_id"] == a["org"] and "messages.send" in me["permissions"]
    cid = ca.post("/api/contacts", json={"email": "x@a.test", "relationship": "member"}).json()["contact_id"]
    assert cb.get(f"/api/contacts/{cid}").status_code == 404
    assert ca.get(f"/api/contacts/{cid}").status_code == 200


def test_csrf_and_viewer(api, orgs):
    a, _ = orgs
    c = api(a, "viewer")
    c.headers.pop("X-CCM-Request")
    assert c.post("/api/contacts", json={"email": "y@a.test"}).status_code == 403
    c.headers["X-CCM-Request"] = "1"
    assert c.post("/api/contacts", json={"email": "y@a.test"}).json()["error"] == "forbidden"


def test_write_endpoints_threadpool(api, orgs, su):
    """Alle Endpunkte mit Body laufen synchron (raw_body-Abhängigkeit): Entwurf, Änderung, Vorschau, Versandsperre, Upload, Org."""
    a, b = orgs
    c = api(a)
    m = c.post("/api/messages", json={"mode": "conversation"})
    assert m.status_code == 201, m.text
    mid, ver = m.json()["message_id"], m.json()["version"]
    p = c.patch(f"/api/messages/{mid}", json={"version": ver, "subject": "Hallo", "body_html": "<p>Hi</p>", "to": [{"email": "t@a.test"}]})
    assert p.status_code == 200, p.text
    assert c.post(f"/api/messages/{mid}/preview", json={}).status_code == 200
    s = c.post(f"/api/messages/{mid}/send", json={}, headers={"Idempotency-Key": "k-" + mid})
    assert s.status_code in (403, 409, 422) and "error" in s.json()
    assert c.post("/api/messages", json={"mode": "nope"}).json()["error"] == "invalid"
    assert c.post("/api/messages", content=b"{kaputt", headers={"Content-Type": "application/json"}).status_code in (400, 422)
    up = c.post("/api/attachments", files={"file": ("a.txt", b"hallo", "text/plain")})
    assert up.status_code in (201, 403, 415, 422), up.text
    assert c.patch("/api/org", json={"primary_color": "#123456"}).status_code == 200
    assert c.patch("/api/org", json={"primary_color": "rot"}).status_code == 422
    assert api(b).patch(f"/api/messages/{mid}", json={"version": ver, "subject": "x"}).status_code == 404
    assert c.post("/hooks/resend", content=b"{}").status_code in (401, 503)
