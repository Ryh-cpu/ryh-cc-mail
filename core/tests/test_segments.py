"""Strang Kontaktfelder und Segmente: Felddefinitionen (Typen, Grenzen, Rechte), Werte je Kontakt (Prüfung in der DB),
Regel-Übersetzer (Einschleusungsversuche, unbekannte Operatoren), Vorschau-Zahlen auf synthetischen Daten, Stand (Snapshot),
Kampagnen-Zielgruppe mit Segmenten, Mandantentrennung und Rechte. Kein externer Dienst beteiligt."""
from __future__ import annotations

import json
import pathlib
import uuid

import psycopg
import pytest

from .conftest import connect, contact


# ------------------------------------------------------------------ Hilfen
def mk(su, org: str, email: str, **kw) -> uuid.UUID:
    cols = {"org_id": org, "email": email, "email_norm": email.lower(), **kw}
    if "custom" in cols:
        cols["custom"] = json.dumps(cols["custom"])
    names = list(cols)
    return su.execute(f"INSERT INTO ccm.contacts({', '.join(names)}) VALUES ({', '.join(['%s'] * len(names))}) RETURNING contact_id",
                      list(cols.values())).fetchone()["contact_id"]


def grant(su, org: str, cid, status: str = "granted"):
    su.execute("""INSERT INTO ccm.consents(org_id, contact_id, purpose, status, at, method, text_version)
                  VALUES (%s,%s,'marketing',%s,clock_timestamp(),'form','v1')""", (org, cid, status))


def field(cl, key: str, type_: str, **kw):
    r = cl.post("/api/contact-fields", json={"key": key, "type": type_, "label": {"en": key.title(), "de": key, "vi": key}, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def preview(cl, definition) -> dict:
    from ccm.app import LIMIT
    for k in [k for k in LIMIT.hits if k.startswith("segpreview:")]:
        LIMIT.hits.pop(k, None)          # Begrenzung eigens geprüft (test_segments_preview_rate_limit)
    r = cl.post("/api/segments/preview", json={"definition": definition})
    assert r.status_code == 200, r.text
    return r.json()


def cond(field_, operator, value=None, **kw):
    d = {"field": field_, "operator": operator, **kw}
    if value is not None:
        d["value"] = value
    return d


def all_(*rules):
    return {"op": "all", "rules": list(rules)}


def any_(*rules):
    return {"op": "any", "rules": list(rules)}


# ------------------------------------------------------------------ Felder
def test_segments_field_types_and_validation(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    for key, t in (("note", "text"), ("score", "number"), ("joined", "date"), ("vip", "boolean")):
        f = field(cl, key, t)
        assert f["type"] == t and f["options"] == [] and f["archived"] is False
    f = field(cl, "plan", "select", options=[{"value": "gold", "label": {"de": "Gold"}}, "silver"])
    assert [o["value"] for o in f["options"]] == ["gold", "silver"]
    field(cl, "langs", "multiselect", options=["en", "de", "vi"])

    bad = [({"key": "1abc", "type": "text", "label": {"en": "x"}}, "key"),
           ({"key": "Bad", "type": "text", "label": {"en": "x"}}, "key"),
           ({"key": "a", "type": "text", "label": {"en": "x"}}, "key"),
           ({"key": "x" * 41, "type": "text", "label": {"en": "x"}}, "key"),
           ({"key": "okkey", "type": "json", "label": {"en": "x"}}, "type"),
           ({"key": "okkey", "type": "text", "label": {"fr": "x"}}, "label"),
           ({"key": "okkey", "type": "text", "label": {}}, "label"),
           ({"key": "okkey", "type": "select", "label": {"en": "x"}}, "options"),
           ({"key": "okkey", "type": "select", "label": {"en": "x"}, "options": ["a", "a"]}, "options"),
           ({"key": "okkey", "type": "text", "label": {"en": "x"}, "options": ["a"]}, "options")]
    for body, fld in bad:
        r = cl.post("/api/contact-fields", json=body)
        assert r.status_code == 422 and fld in r.json()["details"]["fields"], (body, r.text)
    r = cl.post("/api/contact-fields", json={"key": "note", "type": "text", "label": {"en": "x"}})
    assert r.status_code == 409 and r.json()["error"] == "field_exists"
    # key und type sind unveränderlich
    r = cl.patch(f"/api/contact-fields/{f['field_id']}", json={"type": "text"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["type"] == "immutable"
    lst = cl.get("/api/contact-fields").json()
    assert [x["key"] for x in lst["items"]] and lst["max"] == 50


def test_segments_field_limit(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    for i in range(50):
        su.execute("INSERT INTO ccm.contact_fields(org_id, key, label, type) VALUES (%s,%s,'{\"en\":\"x\"}','text')", (a["org"], f"f{i:02d}"))
    r = cl.post("/api/contact-fields", json={"key": "one_more", "type": "text", "label": {"en": "x"}})
    assert r.status_code == 409 and r.json()["error"] == "field_limit_reached" and r.json()["details"]["max"] == 50
    # archivierte zählen mit
    su.execute("UPDATE ccm.contact_fields SET archived = true WHERE org_id = %s", (a["org"],))
    assert cl.post("/api/contact-fields", json={"key": "one_more", "type": "text", "label": {"en": "x"}}).status_code == 409


def test_segments_custom_values(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    field(cl, "note", "text")
    field(cl, "score", "number")
    field(cl, "joined", "date")
    field(cl, "vip", "boolean")
    field(cl, "plan", "select", options=["gold", "silver"])
    field(cl, "langs", "multiselect", options=["en", "de", "vi"])
    req = field(cl, "member_no", "text", required=True)
    cid = contact(su, a["org"], "lan@example.org")

    good = {"note": "  Hallo  ", "score": 12.5, "joined": "2024-02-29", "vip": True, "plan": "gold", "langs": ["de", "vi"],
            "member_no": "A-1"}
    r = cl.patch(f"/api/contacts/{cid}/custom", json={"values": good, "birthday": "1990-12-24"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["custom"]["note"] == "Hallo" and out["custom"]["langs"] == ["de", "vi"] and out["birthday"] == "1990-12-24"
    assert cl.get(f"/api/contacts/{cid}/custom").json()["custom"]["score"] == 12.5

    bad = [({"score": "12"}, "invalid_type"), ({"score": 1e16}, "invalid_value"), ({"joined": "2023-02-29"}, "invalid_value"),
           ({"joined": "24.12.2020"}, "invalid_value"), ({"vip": "yes"}, "invalid_type"), ({"plan": "bronze"}, "not_an_option"),
           ({"langs": ["en", "fr"]}, "not_an_option"), ({"langs": ["en", "en"]}, "invalid_value"), ({"langs": "en"}, "invalid_type"),
           ({"note": "x" * 501}, "too_long"), ({"note": "a\x01b"}, "invalid_value"), ({"unknown_key": 1}, "unknown_field"),
           ({"member_no": None}, "required")]
    for vals, code in bad:
        r = cl.patch(f"/api/contacts/{cid}/custom", json={"values": vals})
        assert r.status_code == 422, (vals, r.text)
        key = next(iter(vals))
        assert r.json()["details"]["fields"]["custom"][key] == code, (vals, r.json())
    assert cl.patch(f"/api/contacts/{cid}/custom", json={"values": {"bad key!": 1}}).status_code == 422
    assert cl.patch(f"/api/contacts/{cid}/custom", json={"birthday": "1890-01-01"}).status_code == 422
    assert cl.patch(f"/api/contacts/{cid}/custom", json={"other": 1}).status_code == 422
    # null entfernt, Pflichtfeld erst nach Archivieren entfernbar
    r = cl.patch(f"/api/contacts/{cid}/custom", json={"values": {"note": None, "langs": []}, "birthday": None})
    assert r.status_code == 200 and "note" not in r.json()["custom"] and "langs" not in r.json()["custom"] and r.json()["birthday"] is None
    assert cl.patch(f"/api/contact-fields/{req['field_id']}", json={"archived": True}).status_code == 200
    r = cl.patch(f"/api/contacts/{cid}/custom", json={"values": {"member_no": "B-2"}})
    assert r.status_code == 422 and r.json()["details"]["fields"]["custom"]["member_no"] == "field_archived"
    assert cl.patch(f"/api/contacts/{cid}/custom", json={"values": {"member_no": None}}).status_code == 200

    # Zweite Sperre: Trigger in der Datenbank auch bei direktem Schreiben der API-Rolle
    with connect("ccm_app") as app_conn:
        app_conn.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        with pytest.raises(psycopg.Error) as e:
            app_conn.execute("UPDATE ccm.contacts SET custom = '{\"plan\": \"bronze\"}' WHERE contact_id = %s", (cid,))
        assert "custom_invalid" in str(e.value)
        with pytest.raises(psycopg.Error):
            app_conn.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, custom)
                                VALUES (%s, 'x@example.org', 'x@example.org', '{"nope": 1}')""", (a["org"],))
    audit = su.execute("SELECT details FROM ccm.audit WHERE action = 'contact.custom_updated' AND org_id = %s", (a["org"],)).fetchall()
    assert audit and all("Hallo" not in json.dumps(x["details"]) for x in audit)    # keine Inhalte im Protokoll


def test_segments_field_options_and_delete(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    plan = field(cl, "plan", "select", options=["gold", "silver", "bronze"])
    cid = contact(su, a["org"], "lan@example.org")
    assert cl.patch(f"/api/contacts/{cid}/custom", json={"values": {"plan": "gold"}}).status_code == 200
    r = cl.patch(f"/api/contact-fields/{plan['field_id']}", json={"options": ["silver", "bronze"]})
    assert r.status_code == 409 and r.json()["error"] == "option_in_use" and r.json()["details"]["contacts"] == 1
    r = cl.patch(f"/api/contact-fields/{plan['field_id']}", json={"options": ["gold", "silver"], "label": {"en": "Plan"}, "position": 3})
    assert r.status_code == 200 and r.json()["position"] == 3 and r.json()["label"] == {"en": "Plan"}
    # in Segment verwendet -> nicht löschbar
    seg = cl.post("/api/segments", json={"name": "Gold", "definition": all_(cond("custom", "eq", "gold", key="plan"))})
    assert seg.status_code == 201, seg.text
    r = cl.delete(f"/api/contact-fields/{plan['field_id']}")
    assert r.status_code == 409 and r.json()["error"] == "field_in_use_by_segments"
    assert cl.delete(f"/api/segments/{seg.json()['segment_id']}").status_code == 204
    r = cl.delete(f"/api/contact-fields/{plan['field_id']}")
    assert r.status_code == 409 and r.json()["error"] == "field_in_use" and r.json()["details"]["contacts"] == 1
    assert cl.delete(f"/api/contact-fields/{plan['field_id']}?purge=true").status_code == 204
    assert su.execute("SELECT custom FROM ccm.contacts WHERE contact_id = %s", (cid,)).fetchone()["custom"] == {}


# ------------------------------------------------------------------ Übersetzer (ohne Datenbank)
FIELDS = {"plan": {"key": "plan", "type": "select", "options": [{"value": "gold"}, {"value": "x' OR '1'='1"}]},
          "note": {"key": "note", "type": "text", "options": []},
          "score": {"key": "score", "type": "number", "options": []}}


def test_segments_compiler_injection_and_errors():
    from ccm.r_segments import compile_definition
    from ccm.security import Fail
    evil = "x'); DROP TABLE ccm.contacts; --"
    defs = [all_(cond("custom", "eq", evil, key="note")),
            all_(cond("custom", "contains", "%_\\' OR 1=1 --", key="note")),
            all_(cond("tags", "has_any", [evil, "a\"b"])),
            all_(cond("email_domain", "in", ["example.org"])),
            all_(cond("custom", "eq", "x' OR '1'='1", key="plan"))]
    for d in defs:
        expr, params, _ = compile_definition(d, FIELDS)
        assert "DROP" not in expr and "OR 1=1" not in expr and "'1'='1" not in expr and "example.org" not in expr
        assert expr.count("%s") == len(params)
    # Schlüssel nie im SQL-Text: unbekannte/ungültige Schlüssel -> 422
    for key in ("note; DROP TABLE x", "Note", "x' OR 1=1", "nope", None, 5):
        with pytest.raises(Fail) as e:
            compile_definition(all_(cond("custom", "eq", "a", key=key)), FIELDS)
        assert e.value.status == 422 and e.value.details["fields"]["definition"] == "unknown_field"
    cases = [(all_(cond("tags", "LIKE", ["a"])), "unknown_operator"),
             (all_(cond("tags", "has_any; DROP", ["a"])), "unknown_operator"),
             ({"op": "xor", "rules": [cond("tags", "has_any", ["a"])]}, "unknown_operator"),
             (all_(cond("custom", "gt", "a", key="note")), "unknown_operator"),
             (all_(cond("custom", "contains", 1, key="score")), "unknown_operator"),
             (all_(cond("email", "eq", "a")), "unknown_field"),
             (all_(cond("custom", "eq", "silver", key="plan")), "not_an_option"),
             (all_(cond("custom", "gt", "1; DROP", key="score")), "invalid_value"),
             (all_(cond("created_at", "within_last_days", "1 day")), "invalid_value"),
             (all_(cond("group", "in_any", ["not-a-uuid"])), "invalid_value"),
             (all_(cond("birthday", "month_day_eq", {"month": 2, "day": 30})), "invalid_value"),
             (all_(cond("email_domain", "eq", "exa mple.org")), "invalid_value"),
             (all_(cond("tags", "has_any", ["a"]) | {"sql": "1=1"}), "invalid_condition"),
             ({"op": "all", "rules": []}, "invalid_group"),
             ({"op": "all"}, "invalid_group"),
             ([], "invalid_group"),
             (all_(any_(all_(any_(cond("tags", "has_any", ["a"]))))), "too_deep"),
             (all_(*[cond("tags", "has_any", ["a"])] * 31), "invalid_group"),
             (all_(any_(*[cond("tags", "has_any", ["a"])] * 20), any_(*[cond("tags", "has_any", ["a"])] * 11)), "too_many_conditions")]
    for d, code in cases:
        with pytest.raises(Fail) as e:
            compile_definition(d, FIELDS)
        assert e.value.status == 422 and e.value.details["fields"]["definition"] == code, (d, e.value.details)
    # Tiefe 3 ist erlaubt
    compile_definition(all_(any_(all_(cond("tags", "has_any", ["a"])))), FIELDS)


def test_segments_import_coercion():
    from ccm.r_segments import coerce_import_value
    sel = {"type": "select", "options": [{"value": "gold", "label": {"de": "Golden"}}]}
    assert coerce_import_value({"type": "number"}, "1.234,5".replace(".", "")) == 1234.5
    assert coerce_import_value({"type": "number"}, "42") == 42
    assert coerce_import_value({"type": "date"}, "24.12.1990") == "1990-12-24"
    assert coerce_import_value({"type": "date"}, "1990-12-24") == "1990-12-24"
    assert coerce_import_value({"type": "boolean"}, "Ja") is True and coerce_import_value({"type": "boolean"}, "không") is False
    assert coerce_import_value(sel, "GOLD") == "gold" and coerce_import_value(sel, "golden") == "gold"
    assert coerce_import_value({"type": "multiselect", "options": [{"value": "a"}, {"value": "b"}]}, "a|b|a") == ["a", "b"]
    assert coerce_import_value({"type": "text"}, "  ") is None
    for f, v in (({"type": "number"}, "abc"), ({"type": "date"}, "31.02.2020"), ({"type": "boolean"}, "maybe"), (sel, "silver"),
                 ({"type": "number"}, "NaN"), ({"type": "number"}, "1e20")):
        with pytest.raises(ValueError):
            coerce_import_value(f, v)


# ------------------------------------------------------------------ Vorschau auf synthetischen Daten
def _dataset(su, org: str, cl):
    field(cl, "score", "number")
    field(cl, "plan", "select", options=["gold", "silver"])
    field(cl, "joined", "date")
    field(cl, "langs", "multiselect", options=["en", "de", "vi"])
    field(cl, "note", "text")
    ids = {}
    ids["a"] = mk(su, org, "a@alpha.test", tags=["vip", "news"], relationship="member", locale="de", birthday="1990-12-24",
                  custom={"score": 10, "plan": "gold", "joined": "2020-01-01", "langs": ["de"], "note": "O'Brien; DROP"})
    ids["b"] = mk(su, org, "b@alpha.test", tags=["news"], relationship="partner", locale="vi", birthday="1985-12-01",
                  custom={"score": 3, "plan": "silver", "langs": ["vi", "en"]})
    ids["c"] = mk(su, org, "c@beta.test", tags=["vip"], relationship="member", locale="en-GB",
                  custom={"score": 7.5, "joined": "2023-06-15"})
    ids["d"] = mk(su, org, "d@beta.test", tags=[], relationship=None, locale=None, birthday="2000-02-29")
    ids["e"] = mk(su, org, "e@gamma.test", tags=["news"], relationship="volunteer", locale="de")
    su.execute("UPDATE ccm.contacts SET created_at = now() - interval '100 days' WHERE contact_id IN (%s, %s)", (ids["d"], ids["e"]))
    grant(su, org, ids["a"])
    grant(su, org, ids["b"])
    grant(su, org, ids["c"], "withdrawn")
    return ids


def test_segments_preview_counts(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    ids = _dataset(su, a["org"], cl)
    g = cl.post("/api/contact-groups", json={"name": "Vorstand"}).json()["group_id"]
    assert cl.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [str(ids["a"]), str(ids["d"])]}).status_code == 200

    expect = [
        (all_(cond("email_domain", "eq", "ALPHA.test")), 2),
        (all_(cond("email_domain", "not_in", ["alpha.test", "beta.test"])), 1),
        (all_(cond("tags", "has_any", ["vip"])), 2),
        (all_(cond("tags", "has_all", ["vip", "news"])), 1),
        (all_(cond("tags", "has_none", ["news"])), 2),
        (all_(cond("relationship", "eq", "member")), 2),
        (all_(cond("relationship", "is_empty")), 1),
        (all_(cond("relationship", "neq", "member")), 3),
        (all_(cond("locale", "eq", "en")), 1),
        (all_(cond("locale", "in", ["de", "vi"])), 3),
        (all_(cond("group", "in_any", [g])), 2),
        (all_(cond("group", "in_none", [g])), 3),
        (all_(cond("custom", "gt", 5, key="score")), 2),
        (all_(cond("custom", "lte", 7.5, key="score")), 2),
        (all_(cond("custom", "is_set", key="score")), 3),
        (all_(cond("custom", "is_empty", key="score")), 2),
        (all_(cond("custom", "in", ["gold", "silver"], key="plan")), 2),
        (all_(cond("custom", "neq", "gold", key="plan")), 4),
        (all_(cond("custom", "gt", "2021-01-01", key="joined")), 1),
        (all_(cond("custom", "contains", "en", key="langs")), 1),
        (all_(cond("custom", "in", ["de", "en"], key="langs")), 2),
        (all_(cond("custom", "contains", "o'brien", key="note")), 1),
        (all_(cond("custom", "eq", "x' OR '1'='1", key="note")), 0),
        (all_(cond("birthday", "month_eq", 12)), 2),
        (all_(cond("birthday", "month_day_eq", {"month": 2, "day": 29})), 1),
        (all_(cond("birthday", "is_empty")), 2),
        (all_(cond("created_at", "within_last_days", 30)), 3),
        (all_(cond("created_at", "older_than_days", 30)), 2),
        (all_(cond("consent_marketing", "eq", "granted")), 2),
        (all_(cond("consent_marketing", "in", ["none", "withdrawn"])), 3),
        (all_(cond("consent_marketing", "eq", "none")), 2),
        # verschachtelt: (vip ODER partner) UND (de ODER Geburtstag im Dezember)
        (all_(any_(cond("tags", "has_any", ["vip"]), cond("relationship", "eq", "partner")),
              any_(cond("locale", "eq", "de"), cond("birthday", "month_eq", 12))), 2),
        (any_(all_(cond("email_domain", "eq", "beta.test"), cond("custom", "is_set", key="score")),
              all_(cond("tags", "has_none", ["vip", "news"]))), 2),
    ]
    for d, n in expect:
        assert preview(cl, d)["count"] == n, d
    p = preview(cl, all_(cond("tags", "has_any", ["news", "vip"])))
    assert p["count"] == 4 and p["marketing_eligible"] == 2 and len(p["sample"]) == 4
    assert set(p["sample"][0]) == {"contact_id", "email", "first_name", "last_name"}
    r = cl.post("/api/segments/preview", json={"definition": all_(cond("tags", "nope", ["a"]))})
    assert r.status_code == 422 and r.json()["details"]["fields"]["definition"] == "unknown_operator"
    assert su.execute("SELECT count(*) AS n FROM ccm.contacts WHERE org_id = %s", (a["org"],)).fetchone()["n"] == 5


def test_segments_engagement_conditions(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    c1 = contact(su, a["org"], "one@example.org")
    c2 = contact(su, a["org"], "two@example.org")
    contact(su, a["org"], "three@example.org")
    camp = su.execute("INSERT INTO ccm.campaigns(org_id, name, created_by, status) VALUES (%s,'N1',%s,'sent') RETURNING campaign_id",
                      (a["org"], a["user"])).fetchone()["campaign_id"]

    def job(cid, email, status, sent_days_ago, test=False):
        j = su.execute("""INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, contact_id, recipient_norm, status, sent_at, is_test)
                          VALUES (%s,%s,'campaign',%s,%s,'sent', now() - make_interval(days => %s), %s) RETURNING job_id""",
                       (a["org"], camp, cid, email, sent_days_ago, test)).fetchone()["job_id"]
        su.execute("""INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, role, contact_id, status)
                      VALUES (%s,%s,%s,%s,%s,'individual',%s,%s)""", (a["org"], camp, j, email, email, cid, status))
    job(c1, "one@example.org", "delivered", 2)
    job(c2, "two@example.org", "delivered", 40)
    assert preview(cl, all_(cond("campaign", "received", str(camp))))["count"] == 2
    assert preview(cl, all_(cond("campaign", "not_received", str(camp))))["count"] == 1
    assert preview(cl, all_(cond("delivered", "within_last_days", 7)))["count"] == 1
    assert preview(cl, all_(cond("delivered", "within_last_days", 60)))["count"] == 2
    assert preview(cl, all_(cond("delivered", "not_within_last_days", 7)))["count"] == 2
    r = cl.post("/api/segments/preview", json={"definition": all_(cond("campaign", "received", str(uuid.uuid4())))})
    assert r.status_code == 422 and r.json()["details"]["fields"]["definition"] == "campaign_not_found"


# ------------------------------------------------------------------ Segmente, Stand, Kampagnen
def test_segments_crud_and_snapshot(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    c1 = contact(su, a["org"], "one@example.org", tags=["vip"])
    contact(su, a["org"], "two@example.org", tags=[])
    d = all_(cond("tags", "has_any", ["vip"]))
    r = cl.post("/api/segments", json={"name": "VIP", "description": "Wichtige", "definition": d})
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["snapshot"]["count"] == 1 and s["snapshot"]["stale"] is False and s["version"] == 1
    assert cl.post("/api/segments", json={"name": "vip", "definition": d}).status_code == 409
    assert cl.post("/api/segments", json={"name": "", "definition": d}).status_code == 422
    assert cl.post("/api/segments", json={"name": "X", "definition": all_(cond("tags", "has", ["a"]))}).status_code == 422

    # neuer passender Kontakt: Stand bleibt, bis aktualisiert wird
    c3 = contact(su, a["org"], "three@example.org", tags=["vip"])
    sid = s["segment_id"]
    assert cl.get(f"/api/segments/{sid}").json()["snapshot"]["count"] == 1
    snap = cl.get(f"/api/segments/{sid}/contacts").json()
    assert snap["total"] == 1 and [i["contact_id"] for i in snap["items"]] == [str(c1)]
    live = cl.get(f"/api/segments/{sid}/contacts?source=live").json()
    assert live["total"] == 2 and {i["contact_id"] for i in live["items"]} == {str(c1), str(c3)}
    assert "marketing_consent" in live["items"][0]
    r = cl.post(f"/api/segments/{sid}/refresh")
    assert r.status_code == 200 and r.json()["snapshot"]["count"] == 2
    assert su.execute("SELECT count(*) AS n FROM ccm.segment_snapshots WHERE segment_id = %s", (sid,)).fetchone()["n"] == 2
    # Paging
    p1 = cl.get(f"/api/segments/{sid}/contacts?limit=1").json()
    p2 = cl.get(f"/api/segments/{sid}/contacts?limit=1&cursor={p1['next_cursor']}").json()
    assert p1["next_cursor"] and p2["next_cursor"] is None and p1["items"][0]["contact_id"] != p2["items"][0]["contact_id"]
    # Definition ändern: Version +1, Stand neu
    r = cl.patch(f"/api/segments/{sid}", json={"version": 1, "definition": all_(cond("tags", "has_none", ["vip"]))})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["snapshot"]["count"] == 1
    assert cl.patch(f"/api/segments/{sid}", json={"version": 1, "name": "Neu"}).status_code == 409
    assert cl.patch(f"/api/segments/{sid}", json={"name": "Neu"}).json()["name"] == "Neu"
    # gelöschter Kontakt verschwindet aus dem Stand
    su.execute("DELETE FROM ccm.contacts WHERE email_norm = 'two@example.org' AND org_id = %s", (a["org"],))
    assert su.execute("SELECT count(*) AS n FROM ccm.segment_snapshots WHERE segment_id = %s", (sid,)).fetchone()["n"] == 0
    lst = cl.get("/api/segments").json()
    assert [x["segment_id"] for x in lst["items"]] == [sid]
    assert cl.delete(f"/api/segments/{sid}").status_code == 204
    assert cl.get(f"/api/segments/{sid}").status_code == 404


def test_segments_campaign_audience_sql(su, orgs, api):
    # 060 ist wiederholbar; erneut einspielen, weil test_campaigns 030 neu einspielt (030 allein kennt keine Segmente)
    for _f in sorted((pathlib.Path(__file__).resolve().parent.parent / "sql").glob("*.sql")):   # 060 und alle späteren (wie im Betrieb)
        if _f.name >= "060_segments.sql":
            su.execute(_f.read_text(encoding="utf-8"))
    a, _ = orgs
    cl = api(a)
    c1 = contact(su, a["org"], "one@example.org", tags=["vip"])
    c2 = contact(su, a["org"], "two@example.org", tags=["vip"])
    c3 = contact(su, a["org"], "three@example.org", tags=["other"])
    for c in (c1, c2, c3):
        grant(su, a["org"], c)
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope) VALUES (%s, ccm.email_hash(%s, 'two@example.org'), 'manual', 'all')",
               (a["org"], a["org"]))
    sid = cl.post("/api/segments", json={"name": "VIP", "definition": all_(cond("tags", "has_any", ["vip"]))}).json()["segment_id"]
    camp = su.execute("""INSERT INTO ccm.campaigns(org_id, name, created_by, audience_segment_ids, audience_tags)
                         VALUES (%s,'N',%s,%s::uuid[],'{}') RETURNING campaign_id""", (a["org"], a["user"], [sid])).fetchone()["campaign_id"]
    rows = su.execute("SELECT email_norm FROM ccm.campaign_recipients(%s, %s)", (a["org"], camp)).fetchall()
    assert [r["email_norm"] for r in rows] == ["one@example.org"]          # Sperre greift, three nicht im Segment
    summ = su.execute("SELECT ccm.audience_summary_v2(%s, '{}', '{other}', %s::uuid[]) AS r", (a["org"], [sid])).fetchone()["r"]
    assert summ["matching"] == 3 and summ["eligible"] == 2                 # Vereinigung Segment ∪ Tag
    # Segment in Verwendung kann nicht gelöscht werden
    r = cl.delete(f"/api/segments/{sid}")
    assert r.status_code == 409 and r.json()["error"] == "segment_in_use"
    chk = su.execute("SELECT ccm.campaign_check(%s, %s, %s) AS r", (a["org"], a["user"], camp)).fetchone()["r"]
    assert chk["audience"]["matching"] == 2
    # ohne Segmente/Gruppen/Tags unverändert: alle Kontakte (wie marketing_audience)
    assert su.execute("SELECT count(*) AS n FROM ccm.marketing_audience_v2(%s, '{}', '{}', '{}')", (a["org"],)).fetchone()["n"] == \
        su.execute("SELECT count(*) AS n FROM ccm.marketing_audience(%s, '{}', '{}')", (a["org"],)).fetchone()["n"]


# ------------------------------------------------------------------ Mandantentrennung und Rechte
def test_segments_tenant_isolation(su, orgs, api):
    a, b = orgs
    ca, cb = api(a), api(b)
    ga = ca.post("/api/contact-groups", json={"name": "A-Gruppe"}).json()["group_id"]
    cid_a = contact(su, a["org"], "a1@example.org")
    assert ca.post(f"/api/contact-groups/{ga}/members", json={"contact_ids": [str(cid_a)]}).status_code == 200
    contact(su, b["org"], "b1@example.org")
    field(ca, "plan", "select", options=["gold"])
    sa = ca.post("/api/segments", json={"name": "A", "definition": all_(cond("group", "in_any", [ga]))}).json()
    assert sa["snapshot"]["count"] == 1

    # B verweist auf Gruppe von A: abgewiesen
    r = cb.post("/api/segments", json={"name": "B", "definition": all_(cond("group", "in_any", [ga]))})
    assert r.status_code == 422 and r.json()["details"]["fields"]["definition"] == "group_not_found"
    r = cb.post("/api/segments/preview", json={"definition": all_(cond("group", "in_any", [ga]))})
    assert r.status_code == 422
    # Feld von A ist für B unbekannt
    r = cb.post("/api/segments/preview", json={"definition": all_(cond("custom", "eq", "gold", key="plan"))})
    assert r.status_code == 422 and r.json()["details"]["fields"]["definition"] == "unknown_field"
    # Segment, Stand, Werte von A aus B: 404
    sid = sa["segment_id"]
    assert cb.get(f"/api/segments/{sid}").status_code == 404
    assert cb.get(f"/api/segments/{sid}/contacts").status_code == 404
    assert cb.post(f"/api/segments/{sid}/refresh").status_code == 404
    assert cb.patch(f"/api/segments/{sid}", json={"name": "x"}).status_code == 404
    assert cb.delete(f"/api/segments/{sid}").status_code == 404
    assert cb.get(f"/api/contacts/{cid_a}/custom").status_code == 404
    assert cb.patch(f"/api/contacts/{cid_a}/custom", json={"birthday": "2000-01-01"}).status_code == 404
    fid = ca.get("/api/contact-fields").json()["items"][0]["field_id"]
    assert cb.patch(f"/api/contact-fields/{fid}", json={"position": 1}).status_code == 404
    assert cb.delete(f"/api/contact-fields/{fid}").status_code == 404
    assert cb.get("/api/segments").json()["items"] == [] and cb.get("/api/contact-fields").json()["items"] == []
    # Direkt übersetzt (ohne Verweisprüfung) unter B: RLS liefert nichts
    from ccm import db
    from ccm.r_segments import compile_definition
    expr, params, _ = compile_definition(all_(cond("group", "in_any", [ga])), {})
    with db.tenant(b["org"]) as cur:
        cur.execute(f"SELECT count(*) AS n FROM ccm.contacts c WHERE c.org_id = %s AND {expr}", [b["org"]] + params)
        assert cur.fetchone()["n"] == 0
        cur.execute("SELECT count(*) AS n FROM ccm.segment_snapshots")
        assert cur.fetchone()["n"] == 0
    # Stand-Zeilen für fremdes Segment kann die API-Rolle nicht anlegen
    with connect("ccm_app") as app_conn:
        app_conn.execute("SELECT set_config('ccm.org_id', %s, false)", (b["org"],))
        with pytest.raises(psycopg.Error):
            app_conn.execute("INSERT INTO ccm.segment_snapshots(org_id, segment_id, contact_id) VALUES (%s,%s,%s)", (b["org"], sid, cid_a))
    # Kampagnen-Zielgruppe von B mit Segment von A: niemand
    camp = su.execute("""INSERT INTO ccm.campaigns(org_id, name, created_by, audience_segment_ids)
                         VALUES (%s,'N',%s,%s::uuid[]) RETURNING campaign_id""", (b["org"], b["user"], [sid])).fetchone()["campaign_id"]
    grant(su, a["org"], cid_a)
    assert su.execute("SELECT count(*) AS n FROM ccm.campaign_recipients(%s, %s)", (b["org"], camp)).fetchone()["n"] == 0


def test_segments_permissions(su, orgs, api):
    a, _ = orgs
    owner = api(a)
    fid = field(owner, "plan", "select", options=["gold"])["field_id"]
    cid = contact(su, a["org"], "one@example.org", tags=["vip"])
    sid = owner.post("/api/segments", json={"name": "VIP", "definition": all_(cond("tags", "has_any", ["vip"]))}).json()["segment_id"]
    viewer = api(a, "viewer")
    d = all_(cond("tags", "has_any", ["vip"]))
    # lesen und Vorschau erlaubt
    assert viewer.get("/api/segments").status_code == 200
    assert viewer.get(f"/api/segments/{sid}").status_code == 200
    assert viewer.get(f"/api/segments/{sid}/contacts").status_code == 200
    assert viewer.post("/api/segments/preview", json={"definition": d}).status_code == 200
    assert viewer.get("/api/contact-fields").status_code == 200
    assert viewer.get(f"/api/contacts/{cid}/custom").status_code == 200
    # schreiben verboten
    for r in (viewer.post("/api/segments", json={"name": "X", "definition": d}),
              viewer.patch(f"/api/segments/{sid}", json={"name": "X"}),
              viewer.delete(f"/api/segments/{sid}"),
              viewer.post(f"/api/segments/{sid}/refresh"),
              viewer.post("/api/contact-fields", json={"key": "abc", "type": "text", "label": {"en": "x"}}),
              viewer.patch(f"/api/contact-fields/{fid}", json={"position": 2}),
              viewer.delete(f"/api/contact-fields/{fid}"),
              viewer.patch(f"/api/contacts/{cid}/custom", json={"values": {"plan": "gold"}})):
        assert r.status_code == 403 and r.json()["error"] == "forbidden", r.text
    # sender: Segmente ja, Felddefinitionen nein
    sender = api(a, "sender")
    assert sender.post("/api/segments", json={"name": "S", "definition": d}).status_code == 201
    assert sender.post("/api/contact-fields", json={"key": "abc", "type": "text", "label": {"en": "x"}}).status_code == 403
    assert sender.patch(f"/api/contacts/{cid}/custom", json={"values": {"plan": "gold"}}).status_code == 200
    # ohne CSRF-Kopf nichts
    from fastapi.testclient import TestClient
    from ccm import app as A
    raw = TestClient(A.app, base_url="https://testserver")
    raw.cookies.update(owner.cookies)
    assert raw.post("/api/segments", json={"name": "Y", "definition": d}).status_code == 403


def test_segments_preview_rate_limit(su, orgs, api):
    a, _ = orgs
    cl = api(a)
    contact(su, a["org"], "one@example.org", tags=["vip"])
    d = {"definition": all_(cond("tags", "has_any", ["vip"]))}
    codes = [cl.post("/api/segments/preview", json=d).status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


# ------------------------------------------------------------------ Patches (docs/patches/segments-*.patch)
# Diese Tests laufen nur, wenn der jeweilige Patch eingespielt ist; sonst werden sie übersprungen.
def _need_patch(name: str):
    import importlib
    ok = {"import": lambda: hasattr(importlib.import_module("ccm.csvimport"), "is_extra"),
          "placeholders": lambda: hasattr(importlib.import_module("ccm.content"), "is_placeholder"),
          "campaign-audience": lambda: "audience_segment_ids" in importlib.import_module("ccm.r_campaigns").CAMP_COLS}[name]()
    if not ok:
        pytest.skip(f"docs/patches/segments-{name}.patch nicht eingespielt")


def _marketing_org(su):
    from .conftest import make_org
    o = make_org(su, f"s-{uuid.uuid4().hex[:10]}", mode="live")
    su.execute("UPDATE ccm.orgs SET marketing_enabled = true, legal_name = 'Netzwerk e.V.', legal_address = 'Hauptstr. 1, Berlin' "
               "WHERE org_id = %s", (o["org"],))
    return o


def _upload(cl, text: str) -> dict:
    r = cl.post("/api/contacts/imports", files={"file": ("kontakte.csv", text.encode(), "text/csv")})
    assert r.status_code == 201, r.text
    return r.json()


def test_segments_patch_import_mapping(su, orgs, api):
    _need_patch("import")
    a, _ = orgs
    cl = api(a)
    field(cl, "plan", "select", options=["gold", "silver"])
    field(cl, "score", "number")
    cl.post("/api/contact-fields", json={"key": "member_no", "type": "text", "label": {"de": "Mitgliedsnummer"}})
    imp = _upload(cl, "Email,Plan,Score,Geburtstag,Mitgliedsnummer,Sonstiges\n"
                      "a@x.test,Gold,\"1,5\",24.12.1990,=cmd,foo\n"
                      "b@x.test,bronze,2,,,\n"
                      "c@x.test,silver,abc,,,\n"
                      "d@x.test,,,,,\n")
    m = imp["suggested_mapping"]
    assert m == {"Email": "email", "Plan": "custom.plan", "Score": "custom.score", "Geburtstag": "birthday",
                 "Mitgliedsnummer": "custom.member_no", "Sonstiges": "ignore"}
    r = cl.post(f"/api/contacts/imports/{imp['import_id']}/commit",
                json={"mapping": m, "relationship": "member", "source_note": "Testimport", "update_existing": True})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["created"] == 2 and res["skipped"] == 2
    assert res["errors"] == [{"row": 3, "code": "value_invalid", "field": "custom.plan"},
                             {"row": 4, "code": "value_invalid", "field": "custom.score"}]
    k = su.execute("SELECT contact_id, custom, birthday::text AS b FROM ccm.contacts WHERE org_id = %s AND email_norm = 'a@x.test'",
                   (a["org"],)).fetchone()
    assert k["custom"] == {"plan": "gold", "score": 1.5, "member_no": "cmd"} and k["b"] == "1990-12-24"
    got = cl.get(f"/api/contacts/{k['contact_id']}").json()          # Kontaktausgabe enthält custom und birthday
    assert got["custom"]["plan"] == "gold" and got["birthday"] == "1990-12-24"
    # Aktualisieren füllt nur leere Werte
    imp2 = _upload(cl, "Email,Plan\nd@x.test,silver\na@x.test,silver\n")
    r = cl.post(f"/api/contacts/imports/{imp2['import_id']}/commit",
                json={"mapping": imp2["suggested_mapping"], "relationship": "member", "source_note": "Zweiter Import",
                      "update_existing": True})
    assert r.status_code == 200 and r.json()["result"]["updated"] == 2
    vals = {x["email_norm"]: x["custom"].get("plan") for x in
            su.execute("SELECT email_norm, custom FROM ccm.contacts WHERE org_id = %s", (a["org"],)).fetchall()}
    assert vals["a@x.test"] == "gold" and vals["d@x.test"] == "silver"


def test_segments_patch_placeholders(su, api):
    _need_patch("placeholders")
    from ccm import content as C
    vals = C.values_for({"first_name": "Lan", "custom": {"plan": "gold", "langs": ["de", "vi"], "vip": True, "score": 2.0,
                                                         "note": "<b>x</b>\nY"}}, "Org")
    assert vals["custom.plan"] == "gold" and vals["custom.langs"] == "de, vi" and vals["custom.vip"] == "yes"
    assert vals["custom.score"] == "2" and vals["custom.note"] == "<b>x</b> Y"
    assert C.fill("<p>{{custom.note}}</p>", vals) == "<p>&lt;b&gt;x&lt;/b&gt; Y</p>"          # Standard: escape=True
    assert C.fill("{{ custom.plan }} {{first_name}}", vals, escape=False) == "gold Lan"
    assert C.placeholders_used("{{custom.plan}} {{ custom.Bad }} {{custom.}} {{custom.x;y}}") == {"custom.plan"}
    assert C.missing_values(["{{custom.unknown}} {{custom.plan}}"], vals) == ["custom.unknown"]
    assert C.is_placeholder("custom.plan") and not C.is_placeholder("custom_plan")

    # Vorschau und Versand-Payload (Worker) einer Kampagne
    from ccm.security import seal
    from ccm.w_campaigns import build_campaign_payload
    o = _marketing_org(su)
    cl = api(o)
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_test_key", str(o["sender"])), o["sender"]))
    field(cl, "note", "text")
    cid = mk(su, o["org"], "lan@x.test", first_name="Lan", tags=["news"], custom={"note": "<i>Hi</i>"})
    grant(su, o["org"], cid)
    r = cl.post("/api/campaigns", json={"name": "N", "subject": "Für {{custom.note}}", "body_html": "<p>{{custom.note}}</p>",
                                        "audience": {"tags": ["news"]}})
    assert r.status_code == 201, r.text
    camp = r.json()
    p = cl.post(f"/api/campaigns/{camp['campaign_id']}/preview", json={}).json()
    assert "&lt;i&gt;Hi&lt;/i&gt;" in p["html"] and "<i>Hi</i>" not in p["html"] and p["missing_fields"] == []
    chk = cl.post(f"/api/campaigns/{camp['campaign_id']}/check").json()
    r = cl.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"confirm": {"version": camp["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 202, r.text
    job = su.execute("SELECT job_id, org_id FROM ccm.send_jobs WHERE campaign_id = %s", (camp["campaign_id"],)).fetchone()
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (o["org"],))
        payload, _key = build_campaign_payload(w.cursor(), job)
    assert "&lt;i&gt;Hi&lt;/i&gt;" in payload["html"] and payload["subject"] == "Für <i>Hi</i>"
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (o["org"],))   # Jobs nie vergeben


def test_segments_patch_campaign_audience(su, orgs, api):
    _need_patch("campaign-audience")
    o = _marketing_org(su)
    cl = api(o)
    for e in ("v1@x.test", "v2@x.test"):
        grant(su, o["org"], mk(su, o["org"], e, tags=["vip"]))
    mk(su, o["org"], "noconsent@x.test", tags=["vip"])
    grant(su, o["org"], mk(su, o["org"], "other@x.test", tags=["other"]))
    sid = cl.post("/api/segments", json={"name": "VIP", "definition": all_(cond("tags", "has_any", ["vip"]))}).json()["segment_id"]
    # Kontakt nach dem letzten Stand: Prüfung/Versand berechnen den Stand neu
    grant(su, o["org"], mk(su, o["org"], "v3@x.test", tags=["vip"]))
    pv = cl.post("/api/campaigns/audience/preview", json={"segment_ids": [sid]}).json()
    assert pv["recipient_count"] == 3 and pv["matching"] == 4
    pv = cl.post("/api/campaigns/audience/preview", json={"segment_ids": [sid], "tags": ["other"]}).json()
    assert pv["recipient_count"] == 4
    r = cl.post("/api/campaigns", json={"name": "N", "subject": "S", "body_html": "<p>Hallo</p>", "audience": {"segment_ids": [sid]}})
    assert r.status_code == 201, r.text
    camp = r.json()
    assert camp["audience"] == {"group_ids": [], "tags": [], "segment_ids": [sid]}
    grant(su, o["org"], mk(su, o["org"], "v4@x.test", tags=["vip"]))
    chk = cl.post(f"/api/campaigns/{camp['campaign_id']}/check").json()
    assert chk["recipient_count"] == 4 and chk["blockers"] == [], chk
    dup = cl.post(f"/api/campaigns/{camp['campaign_id']}/duplicate").json()
    assert dup["audience"]["segment_ids"] == [sid]
    r = cl.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"confirm": {"version": camp["version"], "recipient_count": 4}})
    assert r.status_code == 202, r.text
    sent = {x["recipient_norm"] for x in su.execute("SELECT recipient_norm FROM ccm.send_jobs WHERE campaign_id = %s",
                                                    (camp["campaign_id"],)).fetchall()}
    assert sent == {"v1@x.test", "v2@x.test", "v3@x.test", "v4@x.test"}                   # ohne Einwilligung: nie
    assert cl.delete(f"/api/segments/{sid}").status_code == 409
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (o["org"],))
    # fremdes/unbekanntes Segment
    a, b = orgs
    sb = api(b).post("/api/segments", json={"name": "B", "definition": all_(cond("tags", "has_any", ["x"]))}).json()["segment_id"]
    r = cl.post("/api/campaigns", json={"name": "M", "audience": {"segment_ids": [sb]}})
    assert r.status_code == 422 and r.json()["details"]["fields"]["audience"] == "segment_not_found"
    assert cl.post("/api/campaigns/audience/preview", json={"segment_ids": [sb]}).status_code == 404
    assert cl.post("/api/campaigns/audience/preview", json={"segment_ids": ["x"]}).status_code == 422


def test_empty_audience_is_nobody_and_segment_only_is_valid(su, orgs):
    """Integration 050/060: leere Zielgruppe = niemand; nur Segment = gültige Zielgruppe (kein audience_required)."""
    a, _ = orgs
    n = su.execute("SELECT count(*) AS n FROM ccm.marketing_audience_v2(%s, '{}', '{}', '{}')", (a["org"],)).fetchone()["n"]
    assert n == 0
    src = su.execute("SELECT prosrc FROM pg_proc WHERE proname = 'campaign_blockers'").fetchone()["prosrc"]
    assert "audience_segment_ids" in src
