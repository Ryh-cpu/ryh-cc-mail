"""Kampagnen-Ausbau (Migration 140, ccm/r_campaigns_plus.py, ccm/w_campaigns_plus.py): HTML-Import, Medien, Inhaltsblöcke,
visueller Editor (Bausteine), dynamische Inhalte, A/B-Tests, Empfängerzeitzonen, Folgeversand, Umfragen, Präferenzcenter,
Archiv, Berichte, Duplizieren, Mandantentrennung, Rollen. Resend wird nie aufgerufen (nur Jobs/Payloads geprüft).
Tests mit (patched) brauchen die Patches docs/patches/cplus-*.patch und werden ohne sie übersprungen."""
from __future__ import annotations

import inspect
import io
import json
import random
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from .conftest import add_test_recipient, connect, make_org
from .test_campaigns import check, create, send, subscriber, suppress
from .test_tracking import claim as tclaim
from .test_tracking import deliver, settings, start, sub
from .test_tracking import campaign as tcampaign
from .test_tracking import mk as tmk


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


def P():
    from ccm import w_campaigns_plus
    return w_campaigns_plus


def mk(su) -> dict:
    return tmk(su)


def pub():
    from fastapi.testclient import TestClient
    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-Forwarded-For"] = f"203.0.113.{random.randint(1, 250)}"
    return c


def png(w: int = 4, h: int = 3, color=(10, 120, 200)) -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


def _patched(what: str) -> bool:
    if what == "w_campaigns":
        from ccm import w_campaigns
        return "render_plus" in inspect.getsource(w_campaigns.build_campaign_payload)
    from ccm import app  # noqa: F401 – zuerst die App (lädt alle r_*-Module), sonst Zirkelimport
    from ccm import r_campaigns
    return "ab_parent_id IS NULL" in inspect.getsource(r_campaigns.campaigns_list)


def subs(su, org: str, n: int, prefix: str = "p", **kw) -> list[str]:
    out = []
    for i in range(n):
        e = f"{prefix}{i}@x{random.randint(0, 9999)}.test"
        subscriber(su, org, e, **kw)
        out.append(e)
    return out


def worker(sql: str, args=()):
    with connect("ccm_worker") as w:
        return w.execute(sql, args).fetchone()


# ------------------------------------------------------------------ Migration, Schalter, Rechte
def test_pilot_features_and_permissions(su, api):
    f = su.execute("SELECT features FROM ccm.plans WHERE plan_id = 'pilot'").fetchone()["features"]
    assert all(f.get(k) is True for k in ("ab_tests", "polls", "preference_center", "archive"))
    perms = {(r["role"], r["permission"]) for r in su.execute("SELECT * FROM ccm.role_permissions WHERE permission LIKE 'media.%'")}
    assert ("viewer", "media.read") in perms and ("viewer", "media.write") not in perms and ("sender", "media.write") in perms
    o = mk(su)
    r = api(o).get("/api/campaigns-plus/features")
    assert r.status_code == 200 and r.json()["ab_tests"] is True and r.json()["ab_criteria"] == ["manual"]


# ------------------------------------------------------------------ HTML-Import
def test_import_sanitizes_and_reports(su, api):
    o = mk(su)
    ca = api(o)
    raw = ("<html><head><style>p{color:red}</style><script>alert(1)</script></head><body>"
           "<table width='600' style='background-color:#fff;position:fixed'><tr><td style='padding:8px;background:url(x)'>"
           "<p onclick='x()' style='color:#333'>Hallo {{first_name}}</p>"
           "<img src='https://cdn.example.org/a.png' alt='A'><img src='http://insecure.example.org/b.png'>"
           "<a href='javascript:alert(1)'>bad</a><a href='https://example.org'>ok</a>"
           "<iframe src='https://evil.example'></iframe><form><input name=x></form></td></tr></table><!-- c --></body></html>")
    r = ca.post("/api/campaigns-plus/import-html/check", json={"html": raw})
    assert r.status_code == 200, r.text
    d = r.json()
    h = d["html"]
    for bad in ("<script", "alert", "onclick", "javascript:", "iframe", "<form", "<input", "http://insecure", "url(", "position", "<!--"):
        assert bad not in h, bad
    assert "<table" in h and 'src="https://cdn.example.org/a.png"' in h and "padding:8px" in h and "{{first_name}}" in h
    for w in ("scripts_removed", "style_blocks_removed", "event_handlers_removed", "insecure_images_removed", "external_images",
              "forms_removed", "embeds_removed", "css_properties_removed"):
        assert w in d["warnings"], w
    assert d["report"]["external_images"] == ["https://cdn.example.org/a.png"]
    # zu groß
    r = ca.post("/api/campaigns-plus/import-html/check", json={"html": "<p>" + "x" * (500 * 1024) + "</p>"})
    assert r.status_code == 413
    # in den Entwurf übernehmen (Version)
    camp = create(ca)
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/import-html", json={"html": raw, "version": camp["version"]})
    assert r.status_code == 200 and r.json()["version"] == camp["version"] + 1
    row = su.execute("SELECT body_html FROM ccm.campaigns WHERE campaign_id = %s", (camp["campaign_id"],)).fetchone()
    assert "<table" in row["body_html"] and "<script" not in row["body_html"]
    assert ca.post(f"/api/campaigns/{camp['campaign_id']}/import-html", json={"html": raw, "version": 1}).status_code == 409


# ------------------------------------------------------------------ Medienbibliothek
def test_media_magic_bytes_quota_public(su, api):
    o = mk(su)
    ca = api(o)
    data = png()
    r = ca.post("/api/media", files={"file": ("Logo Neu!.png", data, "image/png")}, data={"alt": "Logo"})
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["filename"] == "Logo-Neu.png" and m["width"] == 4 and m["url"].endswith(f"/m/{o['org']}/{m['media_id']}/Logo-Neu.png")
    # gleiche Datei: Duplikat
    r = ca.post("/api/media", files={"file": ("x.png", data, "image/png")})
    assert r.status_code == 200 and r.json()["duplicate"] is True
    # falsche Magic Bytes / kaputtes Bild / Text als .png
    assert ca.post("/api/media", files={"file": ("a.png", b"GIF89a" + b"\x00" * 20, "image/png")}).status_code == 415
    assert ca.post("/api/media", files={"file": ("a.png", b"\x89PNG\r\n\x1a\n" + b"junk" * 10, "image/png")}).status_code == 415
    assert ca.post("/api/media", files={"file": ("a.svg", b"<svg onload=alert(1)>", "image/svg+xml")}).status_code == 415
    assert ca.post("/api/media", files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024), "image/png")}).status_code == 413
    # öffentlich: Bytes, unveränderlich gecacht, nosniff, CORP; ohne Cookie
    p = pub()
    r = p.get(f"/m/{o['org']}/{m['media_id']}/Logo-Neu.png")
    assert r.status_code == 200 and r.content == data and r.headers["content-type"] == "image/png"
    assert "immutable" in r.headers["cache-control"] and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "cross-origin"
    assert p.get(f"/m/{o['org']}/{m['media_id']}/other.png").status_code == 404
    o2 = mk(su)
    assert p.get(f"/m/{o2['org']}/{m['media_id']}/Logo-Neu.png").status_code == 404
    # Liste/Suche
    assert [x["media_id"] for x in ca.get("/api/media?q=logo").json()["items"]] == [m["media_id"]]
    assert api(o2).get(f"/api/media/{m['media_id']}").status_code == 404                  # Mandantentrennung
    # in Verwendung -> nicht löschbar
    camp = create(ca, body_html=f'<p>x</p>')
    su.execute("UPDATE ccm.campaigns SET body_html = %s WHERE campaign_id = %s", (f'<img src="{m["url"]}">', camp["campaign_id"]))
    r = ca.delete(f"/api/media/{m['media_id']}")
    assert r.status_code == 409 and r.json()["details"]["usage"]["campaigns"] == 1
    su.execute("UPDATE ccm.campaigns SET body_html = '<p>x</p>' WHERE campaign_id = %s", (camp["campaign_id"],))
    assert ca.delete(f"/api/media/{m['media_id']}").status_code == 204
    # Rolle: viewer darf lesen, nicht hochladen
    v = api(o, "viewer")
    assert v.get("/api/media").status_code == 200
    assert v.post("/api/media", files={"file": ("a.png", png(5, 5), "image/png")}).status_code == 403
    # Kontingent: Medien zählen zum Speicher
    plan = f"tiny{uuid.uuid4().hex[:6]}"
    su.execute("""INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, storage_bytes)
                  SELECT %s, 'tiny', monthly_cap, features, 300 FROM ccm.plans WHERE plan_id = 'pilot'""", (plan,))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (plan, o["org"]))
    from PIL import Image
    b = io.BytesIO()
    Image.frombytes("RGB", (40, 40), bytes(random.getrandbits(8) for _ in range(4800))).save(b, "PNG")
    big = b.getvalue()
    assert len(big) > 300
    r = api(o).post("/api/media", files={"file": ("q.png", big, "image/png")})
    assert r.status_code == 429 and r.json()["error"] == "limit_reached"
    assert api(o).post("/api/media", files={"file": ("s.png", png(1, 1, (9, 9, 9)), "image/png")}).status_code == 201


# ------------------------------------------------------------------ Inhaltsblöcke
def test_content_blocks_render_and_validation(su, api):
    o = mk(su)
    ca = api(o)
    r = ca.post("/api/content-blocks", json={"kind": "cta", "name": "Spenden", "variables": {"label": "Jetzt spenden", "url": "https://x.org"},
                                              "html": '<p><a href="[[url]]">[[label]]</a> <script>x</script></p>'})
    assert r.status_code == 201, r.text
    b = r.json()
    assert "<script" not in b["html"]
    r = ca.post(f"/api/content-blocks/{b['block_id']}/render", json={"values": {"label": "<b>Hi</b>", "url": "javascript:alert(1)"}})
    out = r.json()["html"]
    assert "&lt;b&gt;Hi&lt;/b&gt;" in out and "javascript" not in out
    out = ca.post(f"/api/content-blocks/{b['block_id']}/render", json={}).json()["html"]
    assert 'href="https://x.org"' in out and "Jetzt spenden" in out
    r = ca.post("/api/content-blocks", json={"kind": "text", "name": "x", "html": "<p>[[undeclared]]</p>", "variables": {}})
    assert r.status_code == 422 and r.json()["details"]["fields"]["undeclared"] == ["undeclared"]
    r = ca.post("/api/content-blocks", json={"kind": "text", "name": "y", "html": "<p>{{#if locale=de}}x</p>"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["html"] == "dynamic_content_invalid"
    assert ca.post("/api/content-blocks", json={"kind": "nope", "name": "z", "html": "<p>x</p>"}).status_code == 422
    r = ca.patch(f"/api/content-blocks/{b['block_id']}", json={"version": b["version"], "name": "Spenden 2"})
    assert r.status_code == 200 and r.json()["version"] == 2
    assert api(mk(su)).get(f"/api/content-blocks/{b['block_id']}").status_code == 404
    assert api(o, "viewer").post("/api/content-blocks", json={"kind": "text", "name": "v", "html": "<p>x</p>"}).status_code == 403


# ------------------------------------------------------------------ Visueller Editor (Bausteine)
def test_editor_blocks_validate_render_store(su, api):
    o = mk(su)
    ca = api(o)
    su.execute("UPDATE ccm.orgs SET primary_color = '#aa3300' WHERE org_id = %s", (o["org"],))
    gid = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'VIP') RETURNING group_id", (o["org"],)).fetchone()["group_id"]
    blocks = [{"type": "heading", "text": "Hallo <Welt>", "level": 1, "align": "center", "tone": "brand"},
              {"type": "greeting"},
              {"type": "text", "text": "Zeile 1\nZeile 2 {{first_name}}"},
              {"type": "image", "src": "https://cdn.example.org/a.png", "alt": "A", "href": "https://example.org"},
              {"type": "button", "text": "Mehr", "href": "https://example.org/x", "tone": "soft"},
              {"type": "divider"}, {"type": "spacer", "height": 16},
              {"type": "columns", "columns": [{"blocks": [{"type": "text", "text": "L"}]}, {"blocks": [{"type": "quote", "text": "Q", "author": "A"}]}]},
              {"type": "event", "title": "Treffen", "date": "12.1.", "location": "Berlin", "href": "https://example.org/e"},
              {"type": "social", "links": [{"network": "facebook", "url": "https://facebook.com/x"}]},
              {"type": "text", "text": "Nur VIP", "audience": {"group_id": str(gid)}},
              {"type": "footer", "text": "Fußtext"}]
    camp = create(ca)
    r = ca.put(f"/api/campaigns/{camp['campaign_id']}/blocks", json={"version": camp["version"], "blocks": blocks})
    assert r.status_code == 200, r.text
    h = r.json()["html"]
    assert "Hallo &lt;Welt&gt;" in h and "#aa3300" in h and "{{salutation}}," in h and "Zeile 1<br>Zeile 2 {{first_name}}" in h
    assert "<table" in h and 'src="https://cdn.example.org/a.png"' in h and f"{{{{#if group={gid}}}}}" in h
    got = ca.get(f"/api/campaigns/{camp['campaign_id']}/blocks").json()
    assert len(got["blocks"]) == len(blocks) and got["version"] == camp["version"] + 1
    # unsichere Eingaben
    for bad, path in (({"type": "image", "src": "http://x.org/a.png"}, "blocks.0.src"),
                      ({"type": "button", "text": "x", "href": "javascript:alert(1)"}, "blocks.0.href"),
                      ({"type": "image", "src": "https://x.org/a.png\" onerror=\"x"}, "blocks.0.src"),
                      ({"type": "script"}, "blocks.0.type"),
                      ({"type": "text", "text": "x", "audience": {"group_id": "nope"}}, "blocks.0.audience")):
        r = ca.post("/api/campaigns-plus/blocks/render", json={"blocks": [bad]})
        assert r.status_code == 422 and path in r.json()["details"]["fields"], (bad, r.text)
    # Baustein mit Zielgruppe: nur für Mitglieder der Gruppe (Auswertung je Empfänger)
    o_ = su.execute("SELECT o.*, false AS has_logo FROM ccm.orgs o WHERE org_id = %s", (o["org"],)).fetchone()
    c_ = su.execute("SELECT * FROM ccm.campaigns WHERE campaign_id = %s", (camp["campaign_id"],)).fetchone()
    inn = P().render_plus(o_, c_, {"first_name": "Lan"}, "de", "https://u.test/u/x", None, plus={"profile": {"groups": [str(gid)]}})
    out = P().render_plus(o_, c_, {"first_name": "Lan"}, "de", "https://u.test/u/x", None, plus={"profile": {"groups": []}})
    assert "Nur VIP" in inn["html"] and "Nur VIP" not in out["html"]
    assert "https://u.test/u/x" in out["html"] and "Netzwerk" in out["html"]          # Abmeldelink und Impressum immer


# ------------------------------------------------------------------ Dynamische Inhalte
def test_dynamic_content_engine_and_injection():
    p = P()
    ctx = p.dyn_context({"relationship": "Member", "tags": ["VIP", "news"], "custom": {"city": "Hanoi", "nr": 3.0, "ok": True}}, "de")
    t = ("{{#if locale=de}}Hallo{{else}}Hello{{/if}} {{#if tags=vip}}VIP{{/if}}{{#if relationship!=member}}X{{/if}}"
         "{{#if custom.city~han}} HN{{/if}}{{#if custom.nr=3}} drei{{/if}}{{#if custom.ok}} ja{{/if}}{{#if !custom.missing}} leer{{/if}}"
         "{{#if relationship=partner,member}} pm{{/if}}")
    assert p.dyn_apply(t, ctx) == "Hallo VIP HN drei ja leer pm"
    assert p.dyn_apply("{{#if locale=en}}a{{#if tags=news}}b{{/if}}{{else}}c{{/if}}", ctx) == "c"
    # Schachtelung höchstens 3
    assert p.dyn_validate("{{#if locale=de}}{{#if locale=de}}{{#if locale=de}}x{{/if}}{{/if}}{{/if}}") == []
    assert p.dyn_validate("{{#if locale=de}}" * 4 + "x" + "{{/if}}" * 4) == ["nesting_too_deep"]
    for bad in ("{{#if locale=de}}x", "x{{/if}}", "{{#if foo=1}}x{{/if}}", "{{#each tags}}x{{/each}}", "{{#if locale=<script>}}x{{/if}}",
                "{{#if __import__('os')}}x{{/if}}", "{{else}}"):
        assert p.dyn_validate(bad), bad
    # Kontaktdaten werden nie als Vorlage ausgewertet; Platzhalter escaped
    evil = p.dyn_context({"custom": {"city": "{{#if locale=de}}<script>alert(1)</script>{{/if}}"}}, "de")
    body = p.dyn_body("<p>{{#if custom.city}}Stadt: {{custom.city}}{{/if}}</p>", evil)
    from ccm import content as C
    out = C.fill(body, C.values_for({"custom": {"city": "{{#if locale=de}}<script>alert(1)</script>{{/if}}"}}, "Org"))
    assert "<script>" not in out and "&lt;script&gt;" in out
    # entfernte Zweige können kein HTML aufbrechen
    assert "<b>" not in p.dyn_body("<p>{{#if locale=en}}<b>{{/if}}x</p>", ctx) or "</b>" in p.dyn_body("<p>{{#if locale=en}}<b>{{/if}}x</p>", ctx)
    assert "onerror" not in p.dyn_body('<p>{{#if locale=de}}<img src="https://x.org/a.png" onerror="x">{{/if}}</p>', ctx)


def test_dynamic_check_endpoint_and_preview(su, api):
    o = mk(su)
    ca = api(o)
    r = ca.post("/api/campaigns-plus/dynamic/check", json={"body_html": "<p>{{#if tags=vip}}VIP{{else}}Hallo{{/if}}</p>",
                                                           "sample": {"tags": ["VIP"], "locale": "de"}})
    assert r.json()["valid"] is True and "VIP" in r.json()["rendered"] and "Hallo" not in r.json()["rendered"]
    r = ca.post("/api/campaigns-plus/dynamic/check", json={"subject": "{{#if x}}"})
    assert r.json()["valid"] is False
    subscriber(su, o["org"], "dyn@x.test", tags=("news", "vip"))
    camp = create(ca)
    su.execute("UPDATE ccm.campaigns SET body_html = %s WHERE campaign_id = %s",
               ("<p>{{#if tags=vip}}Hallo VIP {{first_name}}{{else}}Hallo{{/if}}</p>", camp["campaign_id"]))
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/preview-plus", json={})
    assert r.status_code == 200, r.text
    assert "Hallo VIP Lan" in r.json()["html"]
    assert "fields" in ca.get("/api/campaigns-plus/dynamic/fields").json()


# ------------------------------------------------------------------ A/B-Tests
def _ab_setup(su, api, n: int, crit: str = "clicks", share: int = 50):
    o = mk(su)
    ca = api(o)
    emails = subs(su, o["org"], n)
    camp = create(ca, subject="Basis")
    if crit == "clicks":
        settings(su, o, "aggregate")
        su.execute("UPDATE ccm.campaigns SET tracking = 'aggregate' WHERE campaign_id = %s", (camp["campaign_id"],))
    r = ca.put(f"/api/campaigns/{camp['campaign_id']}/ab",
               json={"test_share": share, "criterion": crit, "wait_hours": 1,
                     "variants": [{"subject": "A {{first_name}}"}, {"subject": "B", "body_html": "<p>B-Inhalt</p>"}]})
    assert r.status_code == 200, r.text
    return o, ca, camp, emails


def _ab_start(ca, camp, key=None):
    chk = ca.post(f"/api/campaigns/{camp['campaign_id']}/ab/check").json()
    v = ca.get(f"/api/campaigns/{camp['campaign_id']}").json()["version"]
    return chk, ca.post(f"/api/campaigns/{camp['campaign_id']}/ab/start", headers={"Idempotency-Key": str(key or uuid.uuid4())},
                        json={"confirm": {"version": v, "recipient_count": chk["recipient_count"]}})


def test_ab_split_deterministic_winner_remainder(su, api):
    o, ca, camp, emails = _ab_setup(su, api, 12)
    cid = camp["campaign_id"]
    # normaler Versand ist gesperrt, solange ein A/B-Test konfiguriert ist
    assert send(ca, ca.get(f"/api/campaigns/{cid}").json()).status_code == 409
    key = uuid.uuid4()
    chk, r = _ab_start(ca, camp, key)
    assert chk["recipient_count"] == 12 and chk["test_count"] == 6 and chk["blockers"] == []
    assert r.status_code == 202, r.text
    assert r.json()["state"] == "testing"
    _, r2 = _ab_start(ca, camp, key)                                   # gleiche Idempotency-Key -> Wiederholung
    assert r2.status_code == 202 and r2.json()["replay"] is True
    kids = su.execute("SELECT campaign_id, subject FROM ccm.campaigns WHERE ab_parent_id = %s ORDER BY name", (cid,)).fetchall()
    assert [k["subject"] for k in kids] == ["A {{first_name}}", "B"]
    jobs = {k["campaign_id"]: [j["recipient_norm"] for j in su.execute(
        "SELECT recipient_norm FROM ccm.send_jobs WHERE campaign_id = %s", (k["campaign_id"],))] for k in kids}
    assert [len(v) for v in jobs.values()] == [3, 3]
    # deterministisch: Testgruppe = die 6 kleinsten Eimer, reihum verteilt
    buckets = sorted((su.execute("SELECT ccm.cplus_ab_bucket(%s,%s) AS b", (cid, e)).fetchone()["b"], e) for e in emails)
    assert set(sum(jobs.values(), [])) == {e for _, e in buckets[:6]}
    assert su.execute("SELECT ccm.cplus_ab_bucket(%s,%s) AS b", (cid, emails[0])).fetchone()["b"] == \
        su.execute("SELECT ccm.cplus_ab_bucket(%s,%s) AS b", (cid, emails[0])).fetchone()["b"]
    assert su.execute("SELECT count(*) FILTER (WHERE grp = 0) AS r, count(*) AS n FROM ccm.ab_assignments WHERE campaign_id = %s",
                      (cid,)).fetchone() == {"r": 6, "n": 12}
    assert ca.post(f"/api/campaigns/{cid}/resume").status_code == 409            # Elternkampagne nicht von Hand fortsetzen
    # Variante B bekommt menschliche Klicks; Scanner-Klicks bei A zählen nicht
    for k, n_, scanner in ((kids[1]["campaign_id"], 3, False), (kids[0]["campaign_id"], 9, True)):
        su.execute("""INSERT INTO ccm.tracking_counts(org_id, campaign_id, at_hour, metric, ua_class, scanner, n)
                      VALUES (%s,%s,date_trunc('hour', now()),'click','other',%s,%s)""", (o["org"], k, scanner, n_))
    assert worker("SELECT ccm.ab_process(%s) AS r", (cid,))["r"].get("skipped")       # Wartezeit läuft noch
    su.execute("UPDATE ccm.ab_tests SET decide_at = now() - interval '1 minute' WHERE campaign_id = %s", (cid,))
    r = worker("SELECT ccm.ab_process(%s) AS r", (cid,))["r"]
    assert r == {"state": "done", "remainder": 6}
    parent = su.execute("SELECT * FROM ccm.campaigns WHERE campaign_id = %s", (cid,)).fetchone()
    assert parent["status"] == "sending" and parent["subject"] == "B" and parent["body_html"] == "<p>B-Inhalt</p>"
    rest = {j["recipient_norm"] for j in su.execute("SELECT recipient_norm FROM ccm.send_jobs WHERE campaign_id = %s", (cid,))}
    assert rest == {e for _, e in buckets[6:]}
    g = ca.get(f"/api/campaigns/{cid}/ab").json()
    assert g["winner"] == "B" and g["state"] == "done" and g["results"][1]["human_clicks"] == 3
    # Liste ohne Varianten
    items = ca.get("/api/campaigns-plus/campaigns").json()["items"]
    assert [i["campaign_id"] for i in items] == [cid] and items[0]["recipients"] == 12 and items[0]["open_rate"] is None


def test_ab_daily_cap_waits_and_manual_choice(su, api):
    o, ca, camp, emails = _ab_setup(su, api, 4, crit="manual")
    cid = camp["campaign_id"]
    _, r = _ab_start(ca, camp)
    assert r.status_code == 202, r.text
    su.execute("UPDATE ccm.ab_tests SET decide_at = now() - interval '1 minute' WHERE campaign_id = %s", (cid,))
    assert worker("SELECT ccm.ab_process(%s) AS r", (cid,))["r"]["state"] == "awaiting_choice"
    vid = ca.get(f"/api/campaigns/{cid}/ab").json()["variants"][0]["variant_id"]
    assert api(o, "sender").post(f"/api/campaigns/{cid}/ab/winner", json={"variant_id": vid}).status_code == 403
    api(o)
    r = ca.post(f"/api/campaigns/{cid}/ab/winner", json={"variant_id": vid})
    assert r.status_code == 200 and r.json()["state"] == "winner_pending" and r.json()["winner"] == "A"
    # Tageslimit fast verbraucht -> Rest wartet (keine Jobs), nächster Versuch zum Tageswechsel
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity) VALUES (%s,'email_reserved',147)", (o["org"],))
    r = worker("SELECT ccm.ab_process(%s) AS r", (cid,))["r"]
    assert r["waiting"] == "capacity"
    a = su.execute("SELECT * FROM ccm.ab_tests WHERE campaign_id = %s", (cid,)).fetchone()
    assert a["state"] == "winner_pending" and a["next_try_at"] > datetime.now(timezone.utc)
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE campaign_id = %s", (cid,)).fetchone()["n"] == 0
    assert worker("SELECT count(*) AS n FROM ccm.ab_due(50) WHERE campaign_id = %s", (cid,))["n"] == 0
    su.execute("DELETE FROM ccm.usage_ledger WHERE org_id = %s AND job_id IS NULL", (o["org"],))
    su.execute("UPDATE ccm.ab_tests SET next_try_at = now() - interval '1 second' WHERE campaign_id = %s", (cid,))
    from .test_automation import as_worker_pool
    with as_worker_pool():
        assert P().ab_round() >= 1
    assert su.execute("SELECT state FROM ccm.ab_tests WHERE campaign_id = %s", (cid,)).fetchone()["state"] == "done"
    # Rest bekommt Variante A (Betreff aus der Variante)
    assert su.execute("SELECT subject FROM ccm.campaigns WHERE campaign_id = %s", (cid,)).fetchone()["subject"] == "A {{first_name}}"


def test_ab_cancel_propagates_and_validation(su, api):
    o, ca, camp, _ = _ab_setup(su, api, 6, crit="manual")
    cid = camp["campaign_id"]
    # Kriterium Öffnungen braucht empfängerbezogene Messung
    r = ca.put(f"/api/campaigns/{cid}/ab", json={"criterion": "opens", "variants": [{"subject": "a"}, {"subject": "b"}]})
    assert r.status_code == 200
    chk = ca.post(f"/api/campaigns/{cid}/ab/check").json()
    assert "criterion_requires_per_recipient_tracking" in {b["code"] for b in chk["blockers"]}
    _, r = _ab_start(ca, camp)
    assert r.status_code == 422
    ca.put(f"/api/campaigns/{cid}/ab", json={"criterion": "manual", "variants": [{"subject": "a"}, {"subject": "b"}]})
    assert ca.put(f"/api/campaigns/{cid}/ab", json={"variants": [{"subject": "a"}]}).status_code == 422
    assert api(o, "viewer").put(f"/api/campaigns/{cid}/ab", json={"variants": [{"subject": "a"}, {"subject": "b"}]}).status_code == 403
    assert api(o, "sender").post(f"/api/campaigns/{cid}/ab/start", headers={"Idempotency-Key": str(uuid.uuid4())},
                                 json={"confirm": {"version": 1, "recipient_count": 6}}).status_code == 403
    api(o)                                                                 # Rolle zurück auf owner
    _, r = _ab_start(ca, camp)
    assert r.status_code == 202, r.text
    assert ca.post(f"/api/campaigns/{cid}/cancel").status_code == 200
    assert worker("SELECT ccm.ab_process(%s) AS r", (cid,))["r"]["state"] == "cancelled"
    kids = su.execute("SELECT status FROM ccm.campaigns WHERE ab_parent_id = %s", (cid,)).fetchall()
    assert {k["status"] for k in kids} == {"cancelled"}
    assert su.execute("""SELECT count(*) AS n FROM ccm.send_jobs j JOIN ccm.campaigns c USING (campaign_id)
                          WHERE c.ab_parent_id = %s AND j.status = 'queued'""", (cid,)).fetchone()["n"] == 0
    # anderer Mandant sieht nichts
    assert api(mk(su)).get(f"/api/campaigns/{cid}/ab").status_code == 404


# ------------------------------------------------------------------ Empfängerzeitzonen
def test_recipient_timezone_scheduling(su, api):
    o = mk(su)
    ca = api(o)
    c1 = subscriber(su, o["org"], "ny@x.test")
    subscriber(su, o["org"], "hcm@x.test")
    c3 = subscriber(su, o["org"], "mars@x.test")
    assert ca.put(f"/api/contacts/{c1}/timezone", json={"timezone": "America/New_York"}).status_code == 200
    assert ca.put(f"/api/contacts/{c3}/timezone", json={"timezone": "Mars/Base"}).status_code == 422
    su.execute("UPDATE ccm.contacts SET timezone = 'Mars/Base' WHERE contact_id = %s", (c3,))      # ungültig -> Organisation
    camp = create(ca)
    day = (datetime.now(timezone.utc) + timedelta(days=2)).date()
    local = f"{day.isoformat()}T09:00"
    pv = ca.post(f"/api/campaigns/{camp['campaign_id']}/local-time/preview", json={"local_time": local}).json()
    assert {x["timezone"]: x["recipients"] for x in pv["by_timezone"]} == {"America/New_York": 1, "Asia/Ho_Chi_Minh": 2}
    chk = check(ca, camp)
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule-local", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"local_time": local, "confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 202, r.text
    exp = {tz: su.execute("SELECT (%s::timestamp AT TIME ZONE %s) AS t", (f"{day} 09:00", tz)).fetchone()["t"]
           for tz in ("America/New_York", "Asia/Ho_Chi_Minh")}
    jobs = {j["recipient_norm"]: j["not_before"] for j in su.execute(
        "SELECT recipient_norm, not_before FROM ccm.send_jobs WHERE campaign_id = %s", (camp["campaign_id"],))}
    assert jobs == {"ny@x.test": exp["America/New_York"], "hcm@x.test": exp["Asia/Ho_Chi_Minh"], "mars@x.test": exp["Asia/Ho_Chi_Minh"]}
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}/local-time").json()["waiting"] == 3
    # nicht vergebbar vor der Zeit
    assert tclaim(o["org"]) == {}
    # Fenster: höchstens 30 Tage, Ortszeit in der Zukunft, ohne Offset
    camp2 = create(ca)
    chk = check(ca, camp2)
    far = (datetime.now(timezone.utc) + timedelta(days=31)).date().isoformat() + "T09:00"
    for lt, code in ((far, 422), ("2020-01-01T09:00", 422), (local + "+07:00", 422)):
        r = ca.post(f"/api/campaigns/{camp2['campaign_id']}/schedule-local", headers={"Idempotency-Key": str(uuid.uuid4())},
                    json={"local_time": lt, "confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
        assert r.status_code == code, (lt, r.text)


# ------------------------------------------------------------------ Folgeversand
def test_followup_audiences(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    for e in ("a@gmail.com", "b@gmail.com", "c@gmail.com"):
        sub(su, org, e)
    camp = tcampaign(ca, mode="per_recipient")
    cid = camp["campaign_id"]
    # Folgeversand: nicht geklickt / nicht geöffnet / alle
    fu = {}
    for aud in ("non_clickers", "non_openers", "all_received"):
        r = ca.post(f"/api/campaigns/{cid}/followups", json={"audience": aud, "delay_days": 2})
        assert r.status_code == 201, r.text
        fu[aud] = r.json()
    assert send(ca, ca.get(f"/api/campaigns/{fu['all_received']['campaign_id']}").json()).status_code == 409   # nie direkt
    start(ca, camp)
    jobs = tclaim(org)
    deliver(su, list(jobs.values()))
    su.execute("""INSERT INTO ccm.tracking_events(org_id, campaign_id, job_id, kind, ua_class, scanner) VALUES
                  (%s,%s,%s,'click','other',false), (%s,%s,%s,'open','other',false), (%s,%s,%s,'click','other',true),
                  (%s,%s,%s,'open','apple_mpp',false)""",
               (org, cid, jobs["a@gmail.com"]["job_id"], org, cid, jobs["b@gmail.com"]["job_id"], org, cid, jobs["c@gmail.com"]["job_id"],
                org, cid, jobs["c@gmail.com"]["job_id"]))
    for aud, f in fu.items():
        r = ca.post(f"/api/campaigns/{f['campaign_id']}/followup/arm", json={"version": f["version"]})
        assert r.status_code == 200 and r.json()["state"] == "armed", r.text
    due = {r["campaign_id"] for r in connect("ccm_worker").execute("SELECT campaign_id FROM ccm.followup_due(50)").fetchall()}
    assert not due & {f["campaign_id"] for f in fu.values()}
    su.execute("UPDATE ccm.campaigns SET started_at = now() - interval '3 days' WHERE campaign_id = %s", (cid,))
    from .test_automation import as_worker_pool
    with as_worker_pool():
        assert P().followup_round() >= 3
    got = {aud: sorted(j["recipient_norm"] for j in su.execute("SELECT recipient_norm FROM ccm.send_jobs WHERE campaign_id = %s",
                                                                 (f["campaign_id"],))) for aud, f in fu.items()}
    # c: nur Scanner-Klick und Apple-MPP-Öffnung -> zählt als nicht geklickt/nicht geöffnet
    assert got == {"non_clickers": ["b@gmail.com", "c@gmail.com"], "non_openers": ["c@gmail.com"],
                   "all_received": ["a@gmail.com", "b@gmail.com", "c@gmail.com"]}
    assert ca.get(f"/api/campaigns/{cid}/followups").json()["items"][0]["state"] == "sent"
    # ohne empfängerbezogene Messung kein „nicht geklickt“
    o2 = mk(su)
    c2 = api(o2)
    subscriber(su, o2["org"], "x@y.test")
    p2 = create(c2)
    f2 = c2.post(f"/api/campaigns/{p2['campaign_id']}/followups", json={"audience": "non_clickers", "delay_days": 1}).json()
    r = c2.post(f"/api/campaigns/{f2['campaign_id']}/followup/arm", json={"version": f2["version"]})
    assert r.status_code == 422 and "per_recipient" in json.dumps(r.json())


# ------------------------------------------------------------------ Planen mit Ortszeit und Folgeversand (Lovable-Form)
def test_schedule_plus_with_followup(su, api):
    o = mk(su)
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, o["org"], "s1@gmail.com")
    camp = tcampaign(ca, mode="per_recipient")
    chk = check(ca, camp)
    when = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0).isoformat()
    body = {"send_at": when, "recipient_timezone": False,
            "follow_up": {"days": 3, "condition": "not_clicked", "subject": "Erinnerung"},
            "confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}}
    key = str(uuid.uuid4())
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule-plus", headers={"Idempotency-Key": key}, json=body)
    assert r.status_code == 202, r.text
    d = r.json()
    assert d["status"] == "scheduled" and len(d["follow_ups"]) == 1 and d["follow_ups"][0]["state"] == "armed"
    assert d["follow_ups"][0]["audience"] == "non_clickers"
    child = su.execute("SELECT subject, followup_of FROM ccm.campaigns WHERE campaign_id = %s", (d["created_follow_up"],)).fetchone()
    assert child["subject"] == "Erinnerung" and str(child["followup_of"]) == str(camp["campaign_id"])
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/schedule-plus", headers={"Idempotency-Key": key}, json=body)
    assert r.status_code == 202 and r.json()["replay"] is True and len(r.json()["follow_ups"]) == 1     # kein zweiter Folgeversand
    # Ortszeit je Empfänger
    camp2 = tcampaign(ca)
    chk = check(ca, camp2)
    r = ca.post(f"/api/campaigns/{camp2['campaign_id']}/schedule-plus", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"send_at": when, "recipient_timezone": True, "confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 202, r.text
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE campaign_id = %s AND not_before > now()",
                      (camp2["campaign_id"],)).fetchone()["n"] == 1
    # bedingung „not_opened“ ohne Messung -> 422, nichts angelegt
    o2 = mk(su)
    c2 = api(o2)
    subscriber(su, o2["org"], "q@y.test")
    p2 = create(c2)
    chk = check(c2, p2)
    r = c2.post(f"/api/campaigns/{p2['campaign_id']}/schedule-plus", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={**body, "follow_up": {"days": 2, "condition": "not_opened"},
                      "confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 422
    assert su.execute("SELECT count(*) AS n FROM ccm.campaigns WHERE followup_of = %s", (p2["campaign_id"],)).fetchone()["n"] == 0


def test_test_plus_only_test_recipients(su, api):
    o = mk(su)
    ca = api(o)
    subscriber(su, o["org"], "t@x.test")
    add_test_recipient(su, o["org"], "t@x.test")
    camp = create(ca)
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/test-plus", json={"to": "someone@else.test"})
    assert r.status_code == 422 and "send_blocked" in r.text
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/test-plus", json={"to": ["t@x.test"]})
    assert r.status_code == 202, r.text


# ------------------------------------------------------------------ Umfragen
def test_polls_get_does_not_record(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    sub(su, org, "a@gmail.com")
    camp = tcampaign(ca, mode="per_recipient")
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/polls", json={"question": "Wie war's?", "options": ["Gut", "Schlecht"]})
    assert r.status_code == 201, r.text
    poll = r.json()
    assert poll["links"][1].endswith(f"/p/v/{poll['poll_id']}/1") and "Schlecht" in poll["snippet_html"]
    start(ca, camp)
    job = tclaim(org)["a@gmail.com"]
    p = P()
    c = pub()
    tok_r = p.poll_token(poll["poll_id"], 0, "R", job["job_id"])
    tok_a = p.poll_token(poll["poll_id"], 1, "A")
    tok_t = p.poll_token(poll["poll_id"], 1, "T")
    for tok in (tok_r, tok_a, tok_t):
        r = c.get(f"/p/{tok}")
        assert r.status_code == 200 and "<form" in r.text
        assert "script-src" not in r.headers["content-security-policy"] and "nonce-" in r.headers["content-security-policy"]
    res = ca.get(f"/api/polls/{poll['poll_id']}/results").json()
    assert res["total"] == 0                                             # GET (Link-Scanner) zählt nie
    assert c.post(f"/p/{tok_r}", data={"lang": "de"}).status_code == 200
    assert c.post(f"/p/{tok_r}", data={}).status_code == 200            # Änderung, keine Doppelzählung
    assert c.post(f"/p/{tok_a}", data={}).status_code == 200
    assert c.post(f"/p/{tok_t}", data={}).status_code == 200            # Test/Vorschau zählt nicht
    res = ca.get(f"/api/polls/{poll['poll_id']}/results").json()
    assert res["total"] == 2 and res["per_recipient_answers"] == 1 and res["anonymous_answers"] == 1
    assert [x["count"] for x in res["options"]] == [1, 1]
    # manipuliertes Token / fremde Option
    assert c.get(f"/p/{tok_a[:-2]}xx").status_code == 404
    assert c.get(f"/p/{p.poll_token(poll['poll_id'], 5, 'A')}").status_code == 404
    # Vergessen eines Kontakts entfernt seine Antwort
    su.execute("DELETE FROM ccm.contacts WHERE email_norm = 'a@gmail.com' AND org_id = %s", (org,))
    assert ca.get(f"/api/polls/{poll['poll_id']}/results").json()["per_recipient_answers"] == 0
    # geschlossen
    ca.patch(f"/api/polls/{poll['poll_id']}", json={"status": "closed"})
    assert ca.get(f"/api/polls/{poll['poll_id']}/results").json()["status"] == "closed"
    assert c.post(f"/p/{tok_a}", data={}).status_code == 200
    assert ca.get(f"/api/polls/{poll['poll_id']}/results").json()["anonymous_answers"] == 1
    assert api(mk(su)).get(f"/api/polls/{poll['poll_id']}/results").status_code == 404


def test_poll_without_per_recipient_basis_is_anonymous(su, api):
    o = mk(su)
    ca = api(o)
    subscriber(su, o["org"], "x@x.test", tags=("news",))
    camp = create(ca)
    poll = ca.post(f"/api/campaigns/{camp['campaign_id']}/polls", json={"question": "Q", "options": ["a", "b"]}).json()
    assert send(ca, camp).status_code == 202
    job = su.execute("SELECT job_id FROM ccm.send_jobs WHERE campaign_id = %s", (camp["campaign_id"],)).fetchone()
    tok = P().poll_token(poll["poll_id"], 0, "R", job["job_id"])
    assert pub().post(f"/p/{tok}", data={}).status_code == 200
    res = ca.get(f"/api/polls/{poll['poll_id']}/results").json()
    assert res["per_recipient_answers"] == 0 and res["anonymous_answers"] == 1


# ------------------------------------------------------------------ Präferenzcenter
def test_preference_center_flows(su, api):
    from ccm import unsub
    o = mk(su)
    org = o["org"]
    ca = api(o)
    cid = subscriber(su, org, "pc@x.test")
    g1 = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Events') RETURNING group_id", (org,)).fetchone()["group_id"]
    g2 = su.execute("INSERT INTO ccm.contact_groups(org_id, name) VALUES (%s,'Intern') RETURNING group_id", (org,)).fetchone()["group_id"]
    su.execute("INSERT INTO ccm.contact_group_members(org_id, group_id, contact_id) VALUES (%s,%s,%s)", (org, g2, cid))
    path = f"/pc/{org}/{unsub.email_ref('pc@x.test')}/{unsub.token(org, 'pc@x.test', 'marketing')}"
    c = pub()
    assert c.get(path).status_code == 404                                  # nicht aktiviert
    assert api(o, "sender").put("/api/preference-center/settings", json={"enabled": True}).status_code == 403
    api(o)
    assert ca.put("/api/preference-center/settings", json={"enabled": True, "intro": {"de": "Willkommen"}}).status_code == 200
    assert ca.put(f"/api/preference-center/topics/{g1}", json={"public_topic": True, "label": {"de": "Veranstaltungen"}}).status_code == 200
    r = c.get(path + "?lang=de")
    assert r.status_code == 200 and "Veranstaltungen" in r.text and "Intern" not in r.text and "Willkommen" in r.text
    assert "pc@x.test" not in r.text                                       # Adresse maskiert
    # falsches Token / fremde Organisation
    assert c.get(path[:-3] + "AAA").status_code == 404
    assert c.get(path.replace(org, mk(su)["org"])).status_code == 404
    consents_before = su.execute("SELECT count(*) AS n FROM ccm.consents WHERE contact_id = %s", (cid,)).fetchone()["n"]
    r = c.post(path, data={"action": "save", "topic": [str(g1)], "locale": "vi", "pause": "30", "lang": "de"})
    assert r.status_code == 200
    mem = {m["group_id"] for m in su.execute("SELECT group_id FROM ccm.contact_group_members WHERE contact_id = %s", (cid,))}
    assert mem == {g1, g2}                                                 # nicht-öffentliche Gruppe unberührt
    k = su.execute("SELECT locale, marketing_paused_until FROM ccm.contacts WHERE contact_id = %s", (cid,)).fetchone()
    assert k["locale"] == "vi" and k["marketing_paused_until"] > datetime.now(timezone.utc) + timedelta(days=29)
    assert su.execute("SELECT count(*) AS n FROM ccm.consents WHERE contact_id = %s", (cid,)).fetchone()["n"] == consents_before
    # Pause: nicht in der Zielgruppe
    camp = create(ca)
    assert check(ca, camp)["recipient_count"] == 0
    c.post(path, data={"action": "save", "topic": [], "pause": "0"})
    assert check(ca, camp)["recipient_count"] == 1
    assert {m["group_id"] for m in su.execute("SELECT group_id FROM ccm.contact_group_members WHERE contact_id = %s", (cid,))} == {g2}
    # alles abbestellen = Abmeldung (Sperrliste + Widerruf wie /u)
    r = c.post(path, data={"action": "unsubscribe"})
    assert r.status_code == 200
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s AND email_hash = ccm.email_hash(%s,'pc@x.test')",
                      (org, org)).fetchone()["n"] == 1
    assert check(ca, camp)["recipient_count"] == 0
    # Funktion im Tarif aus -> Seite ungültig
    su.execute("INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by) VALUES (%s,'preference_center',false,'test')", (org,))
    assert c.get(path).status_code == 404


# ------------------------------------------------------------------ Archiv
def test_archive_without_personal_data(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "arch@x.test", first="Geheim")
    camp = create(ca, body_html="<p>Hallo {{first_name}} ({{email}}) {{custom.city}}</p><p><a href=\"https://example.org\">Link</a></p>")
    cid = camp["campaign_id"]
    poll = ca.post(f"/api/campaigns/{cid}/polls", json={"question": "Q", "options": ["a", "b"]}).json()
    su.execute("UPDATE ccm.campaigns SET body_html = body_html || %s WHERE campaign_id = %s", (poll["snippet_html"], cid))
    r = ca.put(f"/api/campaigns/{cid}/archive", json={"published": True, "slug": "dezember-news"})
    assert r.status_code == 200 and r.json()["visible"] is False
    c = pub()
    assert c.get(f"/archive/{org}/dezember-news").status_code == 404        # noch nicht versandt
    assert send(ca, ca.get(f"/api/campaigns/{cid}").json()).status_code == 202
    r = c.get(f"/archive/{org}/dezember-news?lang=de")
    assert r.status_code == 200, r.text
    for leak in ("Geheim", "arch@x.test", "/u/", "/t/", "/o/", "/p/v/", "{{"):
        assert leak not in r.text, leak
    assert "Hallo" in r.text and 'href="https://example.org"' in r.text and "Netzwerk" in r.text
    assert "public" in r.headers["cache-control"] and "script-src" not in r.headers["content-security-policy"]
    lst = c.get(f"/archive/{org}")
    assert lst.status_code == 200 and "dezember-news" in lst.text
    assert api(mk(su)).put(f"/api/campaigns/{cid}/archive", json={"published": True}).status_code == 404
    ca.put(f"/api/campaigns/{cid}/archive", json={"published": False})
    assert c.get(f"/archive/{org}/dezember-news").status_code == 404


# ------------------------------------------------------------------ Berichte, Duplizieren
def test_reports_and_duplicate(su, api):
    o = mk(su)
    ca = api(o)
    subscriber(su, o["org"], "r@x.test")
    camp = create(ca)
    cid = camp["campaign_id"]
    poll = ca.post(f"/api/campaigns/{cid}/polls", json={"question": "Q", "options": ["a", "b"]}).json()
    su.execute("UPDATE ccm.campaigns SET body_html = body_html || %s WHERE campaign_id = %s", (poll["snippet_html"], cid))
    ca.put(f"/api/campaigns/{cid}/ab", json={"criterion": "manual", "variants": [{"subject": "a"}, {"body_html": poll["snippet_html"]}]})
    d = ca.post(f"/api/campaigns/{cid}/duplicate-plus")
    assert d.status_code == 201, d.text
    nd = d.json()
    assert nd["copied"]["variants"] == 2 and nd["copied"]["polls"] == 1
    new_poll = ca.get(f"/api/campaigns/{nd['campaign_id']}/polls").json()["items"][0]
    assert new_poll["poll_id"] != poll["poll_id"] and new_poll["in_content"] is True
    v = ca.get(f"/api/campaigns/{nd['campaign_id']}/ab").json()["variants"][1]
    assert new_poll["poll_id"] in v["body_html"] and poll["poll_id"] not in v["body_html"]
    rep = ca.get(f"/api/campaigns/{cid}/report").json()
    assert rep["campaign"]["campaign_id"] == cid and rep["ab_test"]["state"] == "draft" and rep["polls"][0]["total"] == 0
    r = ca.get(f"/api/campaigns/{cid}/report.csv")
    assert r.status_code == 200 and r.text.startswith("﻿section,metric,value") and "polls" in r.text
    r = ca.get(f"/api/campaigns/{cid}/report.html")
    assert r.status_code == 200 and "@media print" in r.text and "nonce-" in r.headers["content-security-policy"]
    assert api(mk(su)).get(f"/api/campaigns/{cid}/report").status_code == 404


# ------------------------------------------------------------------ Kampagnenliste: Öffnungsrate erst ab 5
def test_campaign_list_open_rate(su, api):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    for i in range(5):
        sub(su, org, f"o{i}@gmail.com")
    camp = tcampaign(ca, mode="per_recipient")
    start(ca, camp)
    jobs = list(tclaim(org).values())
    deliver(su, jobs[:4])
    su.execute("""INSERT INTO ccm.tracking_counts(org_id, campaign_id, at_hour, metric, ua_class, scanner, n)
                  VALUES (%s,%s,date_trunc('hour', now()),'uopen_h','other',false,2)""", (org, camp["campaign_id"]))
    item = ca.get("/api/campaigns-plus/campaigns").json()["items"][0]
    assert item["recipients"] == 5 and item["open_rate"] is None            # erst 4 erreicht
    deliver(su, jobs[4:])
    item = ca.get("/api/campaigns-plus/campaigns").json()
    assert item["next_cursor"] is None and item["items"][0]["open_rate"] == 0.4


# ------------------------------------------------------------------ Mit Patches: Versand-Payload
@pytest.mark.skipif(not _patched("w_campaigns"), reason="docs/patches/cplus-w_campaigns.patch nicht angewendet")
def test_patched_payload_dynamic_poll_pref_pause(su, api):
    from .test_tracking import payload
    o = mk(su)
    org = o["org"]
    ca = api(o)
    settings(su, o, "per_recipient")
    cid1 = sub(su, org, "a@gmail.com")
    sub(su, org, "b@gmail.com")
    su.execute("UPDATE ccm.contacts SET tags = ARRAY['news','vip'] WHERE contact_id = %s", (cid1,))
    ca.put("/api/preference-center/settings", json={"enabled": True})
    camp = tcampaign(ca, mode="per_recipient")
    poll = ca.post(f"/api/campaigns/{camp['campaign_id']}/polls", json={"question": "Q", "options": ["a", "b"]}).json()
    su.execute("UPDATE ccm.campaigns SET body_html = %s WHERE campaign_id = %s",
               ("<p>{{#if tags=vip}}VIP {{first_name}}{{else}}Normal{{/if}}</p>" + poll["snippet_html"], camp["campaign_id"]))
    start(ca, camp)
    jobs = tclaim(org)
    pa, pb = payload(org, jobs["a@gmail.com"]), payload(org, jobs["b@gmail.com"])
    assert "VIP Lan" in pa["html"] and "Normal" not in pa["html"] and "Normal" in pb["html"]
    toks = re.findall(r"/p/([A-Za-z0-9_-]{30,90})", pa["html"])
    assert toks and P().parse_poll_token(toks[0])["kind"] == "R"
    assert "/pc/" in pa["html"] and "/pc/" in pa["text"] and "List-Unsubscribe" in pa["headers"]
    su.execute("UPDATE ccm.contacts SET marketing_paused_until = now() + interval '1 day' WHERE contact_id = %s", (cid1,))
    with pytest.raises(LookupError):
        payload(org, jobs["a@gmail.com"])


@pytest.mark.skipif(not _patched("r_campaigns"), reason="docs/patches/cplus-r_campaigns.patch nicht angewendet")
def test_patched_campaign_api(su, api):
    o, ca, camp, _ = _ab_setup(su, api, 4, crit="manual")
    _, r = _ab_start(ca, camp)
    assert r.status_code == 202
    items = ca.get("/api/campaigns").json()["items"]
    assert [i["campaign_id"] for i in items] == [camp["campaign_id"]] and "open_rate" in items[0] and "recipients" in items[0]
    c2 = create(ca, body_html="<table><tr><td style='padding:4px'><img src='https://x.org/a.png'> Text</td></tr></table>")
    assert "<table" in c2["body_html"] and "<img" in c2["body_html"]
    r = ca.post("/api/campaigns", json={"name": "x", "subject": "s", "body_html": "<p>{{#if locale=de}}x</p>", "audience": {"tags": ["news"]}})
    assert r.status_code == 422
    add_test_recipient(su, o["org"], "t2@x.test")
    r = ca.post(f"/api/campaigns/{c2['campaign_id']}/test", json={"to": ["t2@x.test"]})
    assert r.status_code == 202, r.text
