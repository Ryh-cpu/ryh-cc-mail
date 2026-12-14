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
