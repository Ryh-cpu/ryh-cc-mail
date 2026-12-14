"""Tarifstruktur (204) und optionale Stripe-Zuordnung."""
from __future__ import annotations

from .conftest import make_org
from .test_admin import REASON, opc  # noqa: F401 (Fixture)


def test_tariffs_seeded_as_drafts(opc):  # noqa: F811
    opc, _ = opc("operator_admin")
    r = opc.get("/api/admin/plans")
    assert r.status_code == 200, r.text
    plans = {p["plan_id"]: p for p in r.json()["items"]}
    for pid, cap, members, mb, dom in (("essential", 500, 2, 3, 1), ("business", 2000, 5, 10, 2),
                                       ("professional", 5000, 15, 30, 5), ("enterprise", 15000, 50, 100, 15)):
        p = plans[pid]
        assert p["monthly_cap"] == cap and p["max_members"] == members
        assert p["included_quotas"]["mailboxes"] == mb and p["included_quotas"]["domains"] == dom
        assert p["bookable"] is False
    assert plans["essential"]["storage_bytes"] == 5 * 1024 ** 3
    assert plans["free"]["max_members"] == 1 and plans["free"]["max_contacts"] == 100
    assert plans["free"]["features"]["mailboxes"] is False and plans["free"]["monthly_cap"] == 0
    assert plans["trial"]["included_quotas"]["trial_days"] == 14 and plans["trial"]["features"]["ab_tests"] is True
    assert plans["founding-partner"]["visibility"] == "individual"

    s = opc.get("/api/admin/controlling/sales")
    assert s.status_code == 200, s.text
    sp = {p["plan_id"]: p for p in s.json()["plans"]}
    prices = {(x["billing_interval"]): x for x in sp["business"]["prices"] if x["currency"] == "EUR"}
    assert prices["month"]["amount_minor"] == 2490 and prices["year"]["amount_minor"] == 23904
    assert all(x["released_at"] is None for p in sp.values() for x in p["prices"])
    addons = {a["addon_id"]: a for a in s.json()["addons"]}
    assert len(addons) >= 12 and addons["extra-user"]["prices"][0]["amount_minor"] == 290
    assert all(a["bookable"] is False for a in addons.values())


def test_included_quotas_versioned_and_validated(opc):  # noqa: F811
    opc, _ = opc("operator_admin")
    v = next(p for p in opc.get("/api/admin/plans").json()["items"] if p["plan_id"] == "essential")["version"]
    r = opc.put("/api/admin/plans/essential", json={"reason": "Test Kontingent", "plan": {"included_quotas": {"mailboxes": 4, "domains": 1,
                                                                                         "marketing_emails_month": 500}}})
    assert r.status_code == 200, r.text
    assert r.json()["version"] == v + 1 and r.json()["included_quotas"]["mailboxes"] == 4
    bad = opc.put("/api/admin/plans/essential", json={"reason": "Test Kontingent", "plan": {"included_quotas": {"seats": 1}}})
    assert bad.status_code == 422
    bad = opc.put("/api/admin/plans/essential", json={"reason": "Test Kontingent", "plan": {"included_quotas": {"domains": -1}}})
    assert bad.status_code == 422


def test_stripe_refs(su, opc, api):  # noqa: F811
    a = make_org(su, "stripe-org")
    tenant = api(a, "owner")
    ro, _ = opc("operator_readonly")
    opc, _ = opc("operator_admin")
    r = opc.get("/api/admin/billing/stripe-refs")
    assert r.status_code == 200 and r.json()["integration_active"] is False
    ok = opc.put("/api/admin/billing/stripe-refs", json={"reason": "Test Zuordnung", "local_kind": "plan", "local_id": "business",
                                                         "ref_type": "product", "stripe_id": "prod_TestBusiness01"})
    assert ok.status_code == 200, ok.text
    assert any(i["stripe_id"] == "prod_TestBusiness01" for i in ok.json()["items"])
    # Präfix muss zum Typ passen, Typ zum Objekt
    for body in ({"local_kind": "plan", "local_id": "business", "ref_type": "product", "stripe_id": "price_Abcdefgh"},
                 {"local_kind": "plan", "local_id": "business", "ref_type": "customer", "stripe_id": "cus_Abcdefgh"},
                 {"local_kind": "org", "local_id": "x", "ref_type": "customer", "stripe_id": "cus_Abc"},
                 {"local_kind": "plan", "local_id": "business", "ref_type": "product", "stripe_id": "prod_x", "extra": 1}):
        assert opc.put("/api/admin/billing/stripe-refs", json={"reason": "Test Zuordnung", **body}).status_code == 422
    assert opc.put("/api/admin/billing/stripe-refs", json={"reason": "Test Zuordnung", "local_kind": "plan", "local_id": "nope",
                                                           "ref_type": "product", "stripe_id": "prod_Abcdefgh"}).status_code == 404
    dup = opc.put("/api/admin/billing/stripe-refs", json={"reason": "Test Zuordnung", "local_kind": "plan", "local_id": "essential",
                                                          "ref_type": "product", "stripe_id": "prod_TestBusiness01"})
    assert dup.status_code == 409
    rm = opc.put("/api/admin/billing/stripe-refs", json={"reason": "Test Zuordnung", "local_kind": "plan", "local_id": "business",
                                                         "ref_type": "product", "stripe_id": None})
    assert rm.status_code == 200 and not any(i["local_id"] == "business" for i in rm.json()["items"])
    assert opc.get("/api/admin/billing/stripe-refs?local_kind=bogus").status_code == 422
    assert ro.put("/api/admin/billing/stripe-refs", json={"reason": REASON, "local_kind": "org", "local_id": a["org"],
                                                          "ref_type": "customer", "stripe_id": "cus_Abcdefgh"}).status_code == 403
    org = opc.put("/api/admin/billing/stripe-refs", json={"reason": REASON, "local_kind": "org", "local_id": a["org"],
                                                          "ref_type": "subscription", "stripe_id": "sub_Abcdefgh"})
    assert org.status_code == 200, org.text
    assert tenant.get("/api/admin/billing/stripe-refs").status_code == 404          # Mandanten: kein Zugriff
    assert tenant.put("/api/admin/billing/stripe-refs", json={"reason": REASON}).status_code == 404
