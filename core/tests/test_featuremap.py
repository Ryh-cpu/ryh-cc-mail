import json

from ccm import featuremap


def test_catalog_valid_and_build(su):
    cat = json.loads(featuremap.CATALOG.read_text(encoding="utf-8"))
    keys = [f["key"] for f in cat["features"]]
    assert len(keys) == len(set(keys))
    for f in cat["features"]:
        assert f["status"] in ("implemented", "in_development", "prepared", "open")
        assert set(f["gates"]) <= set(cat["gates"])
        assert f["title"]["de"] and f["title"]["en"]
    data = featuremap.build(su.cursor(), "abc", "2.1.0")
    assert "pilot" in data["plans"]
    byk = {f["key"]: f for f in data["features"]}
    assert "pilot" in byk["events"]["entitled_plans"]
    assert byk["ai"]["blocked_by_gates"] == ["ai_global", "ai_org_consent"]
    assert set(data["infrastructure"]) >= {"mail_server", "identity_client", "resend_sending"}
    # keine Geheimnisse: nur boolesche Verfügbarkeit
    assert all(set(v) == {"available", "note"} and isinstance(v["available"], bool) for v in data["infrastructure"].values())
