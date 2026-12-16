"""2.13.0: öffentliche Rechtstexte ohne Anmeldung, Sitzland in den Organisationseinstellungen, typisierte Betreiberansichten
(Support-Liste, Rechtsstand einer Organisation)."""
from __future__ import annotations

from .conftest import make_org
from .test_contract_coverage import anon
from .test_legal import REASON, imp, md, opc, publish  # noqa: F401  (opc ist Fixture)


def test_public_legal_documents(su, opc):
    op = opc()
    publish(op, "impressum", "1.0.0", "de", "# Impressum\n\nKeyperion Germany GmbH")
    publish(op, "impressum", "1.0.0", "vi", "# Thông tin\n\nKeyperion Germany GmbH")
    publish(op, "avv", "1.0.0", "de", "# AVV\n\nText {{org_name}}")
    imp(op, md("datenschutz", "9.9.1", "de", "# Entwurf"))                  # nur Entwurf → nicht öffentlich
    a = anon()
    r = a.get("/api/public/legal")
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=300"
    items = r.json()["items"]
    keys = {(d["doc_key"], d["language"]) for d in items}
    assert ("impressum", "de") in keys and ("impressum", "vi") in keys
    assert not any(d["doc_key"] == "avv" for d in items)                    # AVV nur Vertragsweg
    assert not any(d["doc_key"] == "datenschutz" and d["version"] == "9.9.1" for d in items)   # Entwurf nie
    assert a.get("/api/public/legal?language=vi").json()["items"][0]["language"] == "vi"
    d = a.get("/api/public/legal/impressum").json()
    assert d["language"] == "de" and "Keyperion" in d["body_markdown"] and d["version"] == "1.0.0"
    assert a.get("/api/public/legal/impressum?language=vi").json()["language"] == "vi"
    assert a.get("/api/public/legal/avv").status_code == 404
    assert a.get("/api/public/legal/datenschutz").json().get("version") != "9.9.1"
    assert a.get("/api/public/legal/impressum?language=fr").status_code == 422
    p = a.get("/api/public/legal/impressum/pdf?language=de")
    assert p.status_code == 200 and p.headers["content-type"] == "application/pdf" and b"ENTWURF" not in p.content
    assert a.get("/api/public/legal/avv/pdf").status_code == 404


def test_org_country(su, api):
    o = make_org(su, "ctry")
    c = api(o)
    r = c.patch("/api/org/settings", json={"country": "vn"})
    assert r.status_code == 200, r.text
    assert c.get("/api/org/settings").json()["country"] == "VN"
    assert c.patch("/api/org/settings", json={"country": "VNM"}).status_code == 422
    assert c.patch("/api/org/settings", json={"country": None}).status_code == 200
    assert c.get("/api/org/settings").json()["country"] is None


def test_operator_typed_views(su, api, opc):
    o = make_org(su, "sup-typed")
    c = api(o)
    assert c.post("/api/support", json={"subject": "Hilfe", "message": "Frage"}).status_code in (200, 201)
    op = opc()
    items = op.get("/api/admin/support").json()["items"]
    t = next(x for x in items if x["org_id"] == "sup-typed")
    assert t["status"] == "open" and t["replies"] == 0
    full = op.get(f"/api/admin/support/{t['id']}").json()
    assert full["message"] == "Frage" and full["replies"] == []
    lg = op.get("/api/admin/legal/orgs/sup-typed").json()
    assert lg["org_id"] == "sup-typed" and isinstance(lg["acceptances"], list) and set(lg["dsr"]) == {"open", "overdue"}
