"""Serverbestätigte Vorlagenkollektionen (z. B. sheslays-collection) und dritte Markenfarbe accent_color:
Zuweisung nur durch operator_admin mit Pflichtgrund und Protokoll, Sichtbarkeit nur für die eigene Organisation in
GET /api/me, Betreiberrechte, ungültige Eingaben, Mandantentrennung."""
from __future__ import annotations

from .conftest import make_org
from .test_admin import REASON, opc  # noqa: F401 (Fixture)

KEY = "sheslays-collection"


def test_grant_visible_only_for_own_org(su, orgs, api, opc):  # noqa: F811
    a, b = orgs
    ca, cb = api(a, "viewer"), api(b, "owner")
    assert ca.get("/api/me").json()["collection_grants"] == []
    op, _ = opc("operator_admin")
    r = op.put(f"/api/admin/orgs/{a['org']}/collections/{KEY}", json={"can_use": True, "reason": REASON})
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["collection_key"] == KEY and r.json()["items"][0]["can_use"] is True
    assert ca.get("/api/me").json()["collection_grants"] == [
        {"collection_key": KEY, "org_id": a["org"], "can_use": True, "server_confirmed": True}]
    assert cb.get("/api/me").json()["collection_grants"] == []          # andere Organisation sieht nichts
    # sperren: nicht mehr in /api/me, beim Betreiber mit can_use false sichtbar
    r = op.put(f"/api/admin/orgs/{a['org']}/collections/{KEY}", json={"can_use": False, "reason": REASON})
    assert r.status_code == 200 and r.json()["items"][0]["can_use"] is False
    assert ca.get("/api/me").json()["collection_grants"] == []
    # entfernen
    r = op.put(f"/api/admin/orgs/{a['org']}/collections/{KEY}", json={"can_use": None, "reason": REASON})
    assert r.status_code == 200 and r.json()["items"] == []
    assert op.get(f"/api/admin/orgs/{a['org']}/collections").json() == {"org_id": a["org"], "items": []}
    acts = [x["action"] for x in su.execute("SELECT action FROM ccm.audit WHERE org_id = %s AND action = 'org.collection'",
                                             (a["org"],)).fetchall()]
    assert len(acts) == 3


def test_grant_permissions_and_validation(su, orgs, api, opc):  # noqa: F811
    a, _ = orgs
    tenant = api(a, "owner")
    path = f"/api/admin/orgs/{a['org']}/collections/{KEY}"
    assert tenant.put(path, json={"can_use": True, "reason": REASON}).status_code == 404     # kein Betreiber
    assert tenant.get(f"/api/admin/orgs/{a['org']}/collections").status_code == 404
    ro, _ = opc("operator_readonly")
    assert ro.get(f"/api/admin/orgs/{a['org']}/collections").status_code == 200
    r = ro.put(path, json={"can_use": True, "reason": REASON})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    nomfa, _ = opc("operator_admin", mfa=False)
    assert nomfa.put(path, json={"can_use": True, "reason": REASON}).json()["error"] == "mfa_required"
    op, _ = opc("operator_admin")
    assert op.put(path, json={"can_use": True}).status_code == 422                          # Grund fehlt
    assert op.put(path, json={"can_use": "ja", "reason": REASON}).status_code == 422
    assert op.put(path, json={"reason": REASON}).status_code == 422
    assert op.put(f"/api/admin/orgs/{a['org']}/collections/Bad_Key", json={"can_use": True, "reason": REASON}).status_code == 422
    assert op.put(f"/api/admin/orgs/unknown-org/collections/{KEY}", json={"can_use": True, "reason": REASON}).status_code == 404
    assert op.get("/api/admin/orgs/unknown-org/collections").status_code == 404
    ended = make_org(su, "coll-ended")
    su.execute("UPDATE ccm.orgs SET status = 'ended' WHERE org_id = %s", (ended["org"],))
    r = op.put(f"/api/admin/orgs/{ended['org']}/collections/{KEY}", json={"can_use": True, "reason": REASON})
    assert r.status_code == 409 and r.json()["error"] == "org_ended"
    assert su.execute("SELECT count(*) AS n FROM ccm.org_collection_grants").fetchone()["n"] == 0


def test_accent_color(su, orgs, api):
    a, b = orgs
    owner = api(a, "owner")
    assert owner.get("/api/org/settings").json()["accent_color"] is None
    r = owner.patch("/api/org/settings", json={"accent_color": "#C9A36B"})
    assert r.status_code == 200, r.text
    assert owner.get("/api/org/settings").json()["accent_color"] == "#C9A36B"
    assert api(b, "owner").get("/api/org/settings").json()["accent_color"] is None       # Mandantentrennung
    r = owner.patch("/api/org/settings", json={"accent_color": "gold"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["accent_color"] == "invalid"
    assert owner.patch("/api/org/settings", json={"accent_color": None}).status_code == 200
    assert owner.get("/api/org/settings").json()["accent_color"] is None
    viewer = api(a, "viewer")                     # gleiche Person, jetzt ohne org.settings
    assert viewer.patch("/api/org/settings", json={"accent_color": "#000000"}).status_code == 403
