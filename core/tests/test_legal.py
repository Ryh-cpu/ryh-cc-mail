"""Strang Recht (199_legal.sql, r_legal.py, w_legal.py): Dokumentenregister und Lebenszyklus, Import der echten Rechtstexte
(Kopie von docs/legal unter tests/fixtures/legal), Annahme, individuelle Verträge mit PDF, Gate legal_ready, Unterauftrags-
verarbeiter, Vorfälle, Betreiberzugriffe, Support-Zugriff, Migration ohne Nebenwirkungen."""
from __future__ import annotations

import base64
import hashlib
import pathlib
import uuid
from contextlib import contextmanager

import psycopg
import pytest

from .conftest import SQL, connect, make_org
from .e2e_helpers import member

REASON = "Ticket 4711: Rechtsprüfung durch Betrieb"
FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "legal"
BODY = {
    "agb": "# AGB\n\nGilt für {{org_name}}.",
    "datenschutz": "# Datenschutz\n\nHinweise.",
    "avv": "# AVV\n\nZwischen {{org_name}}, {{org_address}} ({{org_country}}) und der Betreiberin.\n\n"
           "Unterzeichnet: {{signatory_name}}, {{signatory_role}} am {{contract_date}}.",
    "tom": "# TOM\n\n- Verschlüsselung\n- Zugriffskontrolle",
    "pilot_agreement": "# Pilot\n\n{{org_name}} testet {{pilot_duration_days}} Tage.",
}


@pytest.fixture(autouse=True)
def _no_mfa_bypass(monkeypatch):
    monkeypatch.delenv("CCM_ADMIN_ALLOW_NO_MFA", raising=False)


@pytest.fixture()
def opc(su, api):
    def make(role: str = "operator_admin", mfa: bool = True):
        o = make_org(su, f"lop-{uuid.uuid4().hex[:6]}")
        c = api(o, "viewer")
        u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()
        su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                      VALUES (%s,%s,%s,%s,'test')""", (u["identity_issuer"], u["identity_subject"], f"Op {role}", role))
        su.execute("UPDATE ccm.sessions SET mfa = %s WHERE user_id = %s", (mfa, o["user"]))
        return c
    return make


@contextmanager
def worker_cursor():
    with connect("ccm_worker") as conn, conn.cursor() as cur:
        yield cur


def run_worker(monkeypatch) -> None:
    from ccm import w_legal
    with monkeypatch.context() as m:          # nur für diesen Aufruf (db.system ist modulweit)
        m.setattr(w_legal.db, "system", worker_cursor)
        w_legal.legal_round(force=True)


def md(key: str, version: str, lang: str, body: str, title: str | None = None) -> str:
    return (f"---\ndoc_key: {key}\nversion: {version}\nlanguage: {lang}\nstatus: draft\ntitle: \"{title or key.upper()}\"\n"
            f"valid_from: null\nreplaces: null\nreview_required: true\n---\n\n{body}\n")


def imp(op, *contents) -> list:
    r = op.post("/api/admin/legal/documents/import", json={"reason": REASON, "documents": [{"content": x} for x in contents]})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def publish(op, key: str, version: str = "1.0.0", lang: str = "en", body: str | None = None) -> dict:
    x = imp(op, md(key, version, lang, body if body is not None else BODY.get(key, f"# {key}\n\nText.")))[0]
    if x["status"] == "draft":
        for st in ("review", "approved"):
            assert op.post(f"/api/admin/legal/documents/{x['document_id']}/status", json={"reason": REASON, "status": st}).status_code == 200
        r = op.post(f"/api/admin/legal/documents/{x['document_id']}/status",
                    json={"reason": REASON, "status": "published", "confirm": f"PUBLISH {key} {version} {lang}"})
        assert r.status_code == 200, r.text
    return op.get(f"/api/admin/legal/documents/{x['document_id']}").json()


def publish_list(op) -> int:
    r = op.post("/api/admin/legal/subprocessors", json={"reason": REASON, "name": "Hetzner Online GmbH", "purpose": "Hosting",
                                                          "data_categories": ["Kontaktdaten"], "locations": ["DE"], "status": "active"})
    assert r.status_code == 201, r.text
    nxt = len(op.get("/api/admin/legal/subprocessors").json()["lists"]) + 1
    r = op.post("/api/admin/legal/subprocessors/publish", json={"reason": REASON, "confirm": f"PUBLISH LIST {nxt}"})
    assert r.status_code == 201, r.text
    return r.json()["list_version"]


SIGNER = {"name": "Lan Nguyen", "role": "Geschäftsführerin", "email": "lan@example.org", "authorised": True}
LOVABLE = {"controller": {"legal_name": "Muster GmbH"}, "address": {"address": "Hauptstr. 1, 10115 Berlin", "country": "DE"},
           "signatory": {"name": "Lan Nguyen", "role": "Geschäftsführerin"}, "contact": {"email": "recht@example.org"}}


# ------------------------------------------------------------------ Migration
def test_migration_rerun_keeps_modes_and_releases_nothing(su):
    live = make_org(su, f"lv-{uuid.uuid4().hex[:6]}", "live")
    su.execute("UPDATE ccm.orgs SET marketing_enabled = true, marketing_approved_by = 'test', marketing_approved_at = now() "
               "WHERE org_id = %s", (live["org"],))
    before = su.execute("""SELECT (SELECT count(*) FROM ccm.legal_documents) d, (SELECT count(*) FROM ccm.legal_acceptances) a,
                                  (SELECT count(*) FROM ccm.legal_contracts) c,
                                  (SELECT count(*) FROM ccm.legal_subprocessor_lists) l,
                                  (SELECT json_agg(json_build_array(org_id, sending_mode, marketing_enabled) ORDER BY org_id)
                                     FROM ccm.orgs) m""").fetchone()
    su.execute((SQL / "199_legal.sql").read_text(encoding="utf-8"))
    after = su.execute("""SELECT (SELECT count(*) FROM ccm.legal_documents) d, (SELECT count(*) FROM ccm.legal_acceptances) a,
                                 (SELECT count(*) FROM ccm.legal_contracts) c,
                                 (SELECT count(*) FROM ccm.legal_subprocessor_lists) l,
                                 (SELECT json_agg(json_build_array(org_id, sending_mode, marketing_enabled) ORDER BY org_id)
                                    FROM ccm.orgs) m""").fetchone()
    assert after == before                       # Wiederholbar, ändert keine Modi, legt nichts an
    o = su.execute("SELECT sending_mode, marketing_enabled FROM ccm.orgs WHERE org_id = %s", (live["org"],)).fetchone()
    assert o == {"sending_mode": "live", "marketing_enabled": True}
    # Die Migration selbst setzt nichts frei: keine Dokumente, Verträge oder Annahmen aus der Migration
    assert su.execute("SELECT count(*) AS n FROM ccm.legal_documents WHERE imported_by LIKE 'migration%'").fetchone()["n"] == 0
    # Anwendungsrolle kann Freigabe/Status nicht direkt setzen
    with connect("ccm_app") as x, pytest.raises(psycopg.errors.InsufficientPrivilege):
        x.execute("UPDATE ccm.legal_documents SET status = 'published'")
    with connect("ccm_app") as x, pytest.raises(psycopg.errors.InsufficientPrivilege):
        x.execute("SELECT ccm.legal_worker_round()")


# ------------------------------------------------------------------ Import der echten Rechtstexte
def test_import_real_documents_idempotent_draft_only(su, api, orgs, opc):
    op = opc()
    files = sorted(FIX.glob("*/*.md"))
    assert len(files) == 48
    contents = [f.read_text(encoding="utf-8") for f in files]
    res = imp(op, *contents)
    assert len(res) == 48 and {x["result"] for x in res} <= {"created", "unchanged"}
    assert {x["status"] for x in res} == {"draft"}
    keys = {(x["doc_key"], x["language"]) for x in res}
    assert len({k for k, _ in keys}) == 16 and {lang for _, lang in keys} == {"de", "en", "vi"}
    # Hash = SHA-256 des Textes ohne Frontmatter
    one = op.get(f"/api/admin/legal/documents/{res[0]['document_id']}").json()
    assert one["sha256"] == hashlib.sha256(one["body_markdown"].encode()).hexdigest() and one["review_required"] is True
    assert one["body_markdown"].lstrip().startswith(">") or one["body_markdown"].lstrip().startswith("#")
    assert {x["result"] for x in imp(op, *contents)} == {"unchanged"}            # idempotent
    # Mandanten sehen Entwürfe nicht; Katalog meldet not_released
    t = api(orgs[0])
    assert all(d["version"] != "0.1.0" for d in t.get("/api/legal/documents").json()["items"])
    cat = {x["ui_key"]: x for x in t.get("/api/legal/catalog?language=vi").json()["items"]}
    assert set(cat) == {"terms", "privacy", "dpa", "security", "subprocessors", "sending", "ai"}
    assert t.get("/api/legal/documents/impressum?language=de").status_code == 404
    # Entwurf mit geändertem Text wird ersetzt; ungültige Datei → 422
    changed = contents[0].replace("\n---\n", "\n---\n\nZusatz.\n", 1)
    assert imp(op, changed)[0]["result"] == "updated"
    assert imp(op, contents[0])[0]["result"] == "updated"
    r = op.post("/api/admin/legal/documents/import", json={"reason": REASON, "documents": [{"content": "kein Frontmatter"}]})
    assert r.status_code == 422
    assert op.post("/api/admin/legal/documents/import", json={"documents": [{"content": contents[0]}]}).status_code == 422  # Grund fehlt
    lst = op.get("/api/admin/legal/documents?status=draft&doc_key=avv").json()["items"]
    assert {d["language"] for d in lst if d["version"] == "0.1.0"} == {"de", "en", "vi"}
    assert op.get("/api/admin/legal/documents?status=wild").status_code == 422


def test_operator_preview_contract_from_real_drafts(su, api, opc):
    """Vorbereitung wie für SheSlays: AVV und Pilotvereinbarung nur als Entwurf (Vorschau aus nicht veröffentlichten Texten)."""
    op = opc()
    imp(op, *[f.read_text(encoding="utf-8") for f in sorted(FIX.glob("vi/*.md"))])     # vi: keine veröffentlichte Version
    publish_list(op)
    o = make_org(su, f"pv-{uuid.uuid4().hex[:6]}")
    base = f"/api/admin/legal/orgs/{o['org']}"
    body = {"reason": REASON, "kind": "pilot_agreement", "language": "vi", "allow_unpublished": True,
            "signatory": {"name": "Lan Nguyen", "role": "Giám đốc"}}
    r = op.post(f"{base}/contracts", json=body)
    assert r.status_code == 422 and r.json()["details"]["missing"], r.text      # Pflichtangaben fehlen → Liste
    missing = r.json()["details"]["missing"]
    assert "org_name" in missing and "signatory_name" not in missing
    assert op.get(f"{base}/contract-fields").json()["fields"] == {}
    fields = {k: f"Wert {k}" for k in missing}
    fields["pilot_duration_days"] = "90"
    r = op.put(f"{base}/contract-fields", json={"reason": REASON, "fields": fields})
    assert r.status_code == 200 and r.json()["fields"]["pilot_duration_days"] == "90"
    assert op.put(f"{base}/contract-fields", json={"reason": REASON}).status_code == 422
    r = op.post(f"{base}/contracts", json=body)
    assert r.status_code == 201, r.text
    k = r.json()
    assert k["status"] == "draft" and k["preview"] is True and k["created_by"].startswith("operator:")
    full = op.get(f"/api/admin/legal/contracts/{k['contract_id']}").json()
    assert "{{" not in full["rendered_text"] and "Wert org_name" in full["rendered_text"]
    pdf = op.get(f"/api/admin/legal/contracts/{k['contract_id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and b"ENTWURF" in pdf.content
    assert k["sha256"].encode() in pdf.content
    # Organisation kann eine Vorschau nicht unterzeichnen; nichts angenommen, nichts freigeschaltet
    t = api(o)
    r = t.post(f"/api/legal/contracts/{k['contract_id']}/sign", json={"sha256": k["sha256"], "signatory": SIGNER})
    assert r.status_code in (409, 422)
    st = su.execute("SELECT sending_mode, marketing_enabled FROM ccm.orgs WHERE org_id = %s", (o["org"],)).fetchone()
    assert st == {"sending_mode": "internal_only", "marketing_enabled": False}
    assert su.execute("SELECT count(*) AS n FROM ccm.legal_acceptances WHERE org_id = %s", (o["org"],)).fetchone()["n"] == 0
    view = op.get(base).json()
    assert view["legal"]["ready"] is False and view["contracts"][0]["preview"] is True


# ------------------------------------------------------------------ Lebenszyklus
def test_lifecycle_immutability_worker(su, api, orgs, opc, monkeypatch):
    op, ro, nomfa = opc(), opc("operator_readonly"), opc(mfa=False)
    key = f"t{uuid.uuid4().hex[:8]}"
    d = imp(op, md(key, "1.0.0", "en", "# Test\n\nVersion eins."))[0]
    did = d["document_id"]
    st = lambda s, **kw: op.post(f"/api/admin/legal/documents/{did}/status", json={"reason": REASON, "status": s, **kw})  # noqa: E731
    assert st("published").status_code == 409                                    # kein Sprung
    assert ro.post(f"/api/admin/legal/documents/{did}/status", json={"reason": REASON, "status": "review"}).status_code == 403
    assert nomfa.get("/api/admin/legal/documents").json()["error"] == "mfa_required"
    assert api(orgs[0]).get("/api/admin/legal/documents").status_code == 404
    assert op.post(f"/api/admin/legal/documents/{did}/status", json={"status": "review"}).status_code == 422   # Grund fehlt
    assert st("review").status_code == 200 and st("approved").status_code == 200
    assert st("published").json()["error"] == "confirm_mismatch"
    pdf = op.get(f"/api/admin/legal/documents/{did}/pdf").content
    assert b"ENTWURF" in pdf
    r = st("published", confirm=f"PUBLISH {key} 1.0.0 en")
    assert r.status_code == 200 and r.json()["status"] == "published" and r.json()["published_by"].startswith("operator:")
    # unveränderlich ab published
    with pytest.raises(psycopg.Error):
        su.execute("UPDATE ccm.legal_documents SET body_markdown = 'neu' WHERE document_id = %s", (did,))
    with pytest.raises(psycopg.Error):
        su.execute("DELETE FROM ccm.legal_documents WHERE document_id = %s", (did,))
    assert st("draft").status_code == 409
    r = op.post("/api/admin/legal/documents/import", json={"reason": REASON, "documents": [{"content": md(key, "1.0.0", "en", "anders")}]})
    assert r.status_code == 409 and r.json()["error"] == "conflict"
    # Mandant liest veröffentlichte Version (+ PDF deterministisch)
    t = api(orgs[0])
    doc = t.get(f"/api/legal/documents/{key}?language=en").json()
    assert doc["version"] == "1.0.0" and doc["body_markdown"].startswith("# Test")
    p1, p2 = t.get(f"/api/legal/documents/{key}/pdf?language=en"), t.get(f"/api/legal/documents/{key}/pdf?language=en")
    assert p1.status_code == 200 and p1.headers["content-type"] == "application/pdf" and p1.content == p2.content
    assert doc["sha256"].encode() in p1.content and b"FINAL" in p1.content and b"ENTWURF" not in p1.content
    # Worker: published → in_force; neue Version löst ab; approved bleibt unberührt
    run_worker(monkeypatch)
    assert op.get(f"/api/admin/legal/documents/{did}").json()["status"] == "in_force"
    d2 = publish(op, key, "1.1.0", "en", "# Test\n\nVersion zwei.")
    d3 = imp(op, md(key, "1.2.0", "en", "# Test\n\nVersion drei."))[0]
    for s in ("review", "approved"):
        op.post(f"/api/admin/legal/documents/{d3['document_id']}/status", json={"reason": REASON, "status": s})
    run_worker(monkeypatch)
    assert op.get(f"/api/admin/legal/documents/{did}").json()["status"] == "superseded"
    assert op.get(f"/api/admin/legal/documents/{d2['document_id']}").json()["status"] == "in_force"
    assert op.get(f"/api/admin/legal/documents/{d3['document_id']}").json()["status"] == "approved"
    hist = t.get(f"/api/legal/history?doc_key={key}").json()["items"]
    assert [h["version"] for h in hist] == ["1.1.0", "1.0.0"] and hist[1]["status"] == "superseded"
    assert t.get(f"/api/legal/documents/{key}?language=en").json()["version"] == "1.1.0"
    assert t.get(f"/api/legal/documents/{key}?language=en&version=1.0.0").json()["status"] == "superseded"
    assert t.get(f"/api/legal/documents/{key}?version=1.2.0").status_code == 404           # nicht veröffentlicht
    assert st("archived").status_code == 200
    assert t.get("/api/legal/history?doc_key=Bad!").status_code == 422


# ------------------------------------------------------------------ Annahme
def test_acceptance_flow(su, api, orgs, opc):
    a, b = orgs
    op = opc()
    t, tb = api(a), api(b, "owner")
    r = t.post("/api/legal/acceptances", json={"doc_key": "aup", "version": "9.9.9", "language": "en", "sha256": "0" * 64,
                                               "signatory": SIGNER})
    assert r.status_code == 409 and r.json()["error"] == "document_not_released"     # nichts veröffentlicht → 409
    agb = publish(op, "agb")
    priv = publish(op, "datenschutz")
    cat = {x["ui_key"]: x for x in t.get("/api/legal/catalog?language=en").json()["items"]}
    assert cat["terms"]["status"] == "released" and cat["terms"]["version"] == "1.0.0" and cat["terms"]["required"] is True
    assert cat["terms"]["released_at"] and cat["terms"]["accepted"] is False and cat["dpa"]["required"] is True
    body = {"doc_key": "agb", "version": "1.0.0", "language": "en", "sha256": agb["sha256"]}
    r = t.post("/api/legal/acceptances", json={**body, "signatory": {**SIGNER, "authorised": False}})
    assert r.status_code == 422 and "signatory.authorised" in r.json()["details"]["fields"]
    r = t.post("/api/legal/acceptances", json={**body, "sha256": "f" * 64, "signatory": SIGNER})
    assert r.status_code == 409 and r.json()["error"] == "version_conflict"
    r = t.post("/api/legal/acceptances", json={**body, "signatory": SIGNER}, headers={"User-Agent": "Testbrowser"})
    assert r.status_code == 201, r.text
    acc = r.json()
    assert acc["signer_role"] == "owner" and acc["signatory_name"] == "Lan Nguyen" and acc["signatory_title"] == "Geschäftsführerin"
    r2 = t.post("/api/legal/acceptances", json={**body, "signatory": SIGNER})
    assert r2.status_code == 200 and r2.json()["acceptance_id"] == acc["acceptance_id"]          # idempotent
    row = su.execute("SELECT ip_prefix, ua_hash FROM ccm.legal_acceptances WHERE acceptance_id = %s", (acc["acceptance_id"],)).fetchone()
    assert row["ua_hash"] == hashlib.sha256(b"Testbrowser").digest()
    r = t.post("/api/legal/acceptances", json={"ui_key": "privacy", "version": "1.0.0", "language": "en", "sha256": priv["sha256"],
                                               "signatory": SIGNER})
    assert r.status_code == 201 and r.json()["doc_key"] == "datenschutz"
    r = t.post("/api/legal/acceptances", json={"doc_key": "avv", "version": "1.0.0", "language": "en", "sha256": "0" * 64,
                                               "signatory": SIGNER})
    assert r.status_code == 422 and r.json()["details"]["fields"]["doc_key"] == "contract_required"
    with pytest.raises(psycopg.Error):
        su.execute("UPDATE ccm.legal_acceptances SET version = 'x' WHERE acceptance_id = %s", (acc["acceptance_id"],))
    hist = t.get("/api/legal/acceptances").json()["items"]
    assert {h["doc_key"] for h in hist} == {"agb", "datenschutz"}
    assert tb.get("/api/legal/acceptances").json()["items"] == []                  # Mandantentrennung
    assert member(su, a, "viewer").post("/api/legal/acceptances", json={**body, "signatory": SIGNER}).status_code == 403
    st = t.get("/api/legal/status").json()
    items = {x["doc_key"]: x for x in st["items"]}
    assert items["agb"]["ok"] and items["datenschutz"]["ok"] and not st["ready"] and st["sending_mode"] == "internal_only"
    docs = {d["doc_key"]: d for d in api(a).get("/api/legal/documents?language=en").json()["items"]}
    assert docs["agb"]["accepted"] and docs["agb"]["ui_key"] == "terms" and docs["agb"]["required"] == "accept"
    assert t.get("/api/legal/documents/agb?language=en").json()["accepted_at"]


# ------------------------------------------------------------------ Verträge, Gate, Unterauftragsverarbeiter
def test_contracts_countersign_gate(su, api, opc, monkeypatch):
    op, ro = opc(), opc("operator_readonly")
    o = make_org(su, f"lg-{uuid.uuid4().hex[:6]}")
    org, t = o["org"], api(o)
    base = f"/api/admin/orgs/{org}"
    # Gate vor Freigabe: Marketing und live → 409 legal_not_ready (zusätzlich zu bestehenden Bedingungen)
    r = op.post(f"{base}/marketing", json={"reason": REASON, "enabled": True, "approved_by": "Lars", "confirm": f"MARKETING {org}"})
    assert r.status_code == 409 and r.json()["error"] == "legal_not_ready" and r.json()["details"]["missing"]
    r = op.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "live", "approved_by": "Lars", "confirm": f"LIVE {org}"})
    assert r.status_code == 409 and r.json()["error"] == "legal_not_ready"
    for k in ("agb", "datenschutz", "avv", "tom", "pilot_agreement"):
        publish(op, k)
    lv = publish_list(op)
    sp = op.get("/api/admin/legal/subprocessors").json()
    sid = sp["items"][0]["subprocessor_id"]
    r = op.patch(f"/api/admin/legal/subprocessors/{sid}", json={"reason": REASON, "locations": ["DE", "FI"]})
    assert r.status_code == 200 and r.json()["version"] >= 2
    assert op.post("/api/admin/legal/subprocessors/publish", json={"reason": REASON, "confirm": "PUBLISH LIST 999"}).status_code == 409
    assert ro.post("/api/admin/legal/subprocessors", json={"reason": REASON, "name": "X", "purpose": "Y"}).status_code == 403
    assert any(h["subprocessor_id"] == sid for h in op.get("/api/admin/legal/subprocessors").json()["history"])
    lst = t.get("/api/legal/subprocessors").json()
    assert lst["list_version"] == lv and lst["items"] and lst["acknowledged_at"] is None
    assert t.post("/api/legal/acceptances", json={"doc_key": "subprocessor_list", "version": str(lv), "sha256": lst["sha256"],
                                                  "signatory": SIGNER}).status_code == 201
    for k in ("agb", "datenschutz"):
        d = t.get(f"/api/legal/documents/{k}?language=en").json()
        assert t.post("/api/legal/acceptances", json={"doc_key": k, "version": d["version"], "language": "en", "sha256": d["sha256"],
                                                      "signatory": SIGNER}).status_code == 201
    # Vorschau ohne Speichern (Felder wie im Legal Center)
    pv = t.post("/api/legal/contracts/preview", json={"kind": "avv", "language": "en"}).json()
    assert pv["draft"] is True and "org_name" in pv["missing"] and "[org_name]" in pv["rendered_text"]
    pv = t.post("/api/legal/contracts/preview", json={"kind": "avv", "language": "en", **LOVABLE}).json()
    assert pv["missing"] == [] and "Muster GmbH" in pv["rendered_text"] and "Hetzner" in pv["rendered_text"]
    assert su.execute("SELECT count(*) AS n FROM ccm.legal_contracts WHERE org_id = %s", (org,)).fetchone()["n"] == 0
    # Speichern: fehlende Angaben → 422 mit Liste
    r = t.post("/api/legal/contracts", json={"kind": "avv", "language": "en"})
    assert r.status_code == 422 and "org_name" in r.json()["details"]["missing"]
    assert t.post("/api/legal/contracts", json={"kind": "avv", "language": "en", "fields": {"fee_amount": "0"}}).status_code == 422
    r = t.post("/api/legal/contracts", json={"kind": "avv", "language": "en", **LOVABLE})
    assert r.status_code == 201, r.text
    k = r.json()
    assert k["status"] == "draft" and k["preview"] is False and k["documents"]["subprocessor_list"]["list_version"] == lv
    assert t.post("/api/legal/contracts", json={"kind": "avv", "language": "en", **LOVABLE}).json()["contract_id"] == k["contract_id"]
    full = t.get(f"/api/legal/contracts/{k['contract_id']}").json()
    assert "Muster GmbH, Hauptstr. 1, 10115 Berlin (DE)" in full["rendered_text"] and "Annex 2" in full["rendered_text"]
    assert full["sha256"] == hashlib.sha256(full["rendered_text"].encode()).hexdigest()
    assert b"ENTWURF" in t.get(f"/api/legal/contracts/{k['contract_id']}/pdf").content
    with pytest.raises(psycopg.Error):
        su.execute("UPDATE ccm.legal_contracts SET rendered_text = 'x' WHERE contract_id = %s", (k["contract_id"],))
    sign = f"/api/legal/contracts/{k['contract_id']}/sign"
    assert t.post(sign, json={"sha256": k["sha256"], "signatory": {**SIGNER, "name": "Jemand Anders"}}).status_code == 422
    assert t.post(sign, json={"sha256": "0" * 64, "signatory": SIGNER}).json()["error"] == "version_conflict"
    r = t.post(sign, json={"sha256": k["sha256"], "signatory": SIGNER})
    assert r.status_code == 200 and r.json()["status"] == "signed_customer"
    assert t.post(sign, json={"sha256": k["sha256"], "signatory": SIGNER}).json()["error"] == "invalid_state"
    items = {x["doc_key"]: x for x in t.get("/api/legal/status").json()["items"]}
    assert items["avv"]["reason"] == "awaiting_countersignature"
    # Gegenzeichnung: nur operator_admin, Bestätigung, nie automatisch
    cs = f"/api/admin/legal/contracts/{k['contract_id']}/countersign"
    assert ro.post(cs, json={"reason": REASON, "signatory_name": "Lars", "confirm": f"COUNTERSIGN {k['contract_id']}"}).status_code == 403
    assert op.post(cs, json={"reason": REASON, "signatory_name": "Lars", "confirm": "ja"}).json()["error"] == "confirm_mismatch"
    r = op.post(cs, json={"reason": REASON, "signatory_name": "Lars", "confirm": f"COUNTERSIGN {k['contract_id']}"})
    assert r.status_code == 200 and r.json()["status"] == "countersigned"
    pdf = op.get(f"/api/admin/legal/contracts/{k['contract_id']}/pdf").content
    assert b"FINAL" in pdf and b"ENTWURF" not in pdf
    # Pilotvereinbarung (Tarif pilot): Laufzeit aus den Vertragsangaben des Betreibers
    r = t.post("/api/legal/contracts", json={"kind": "pilot_agreement", "language": "en", **LOVABLE})
    assert r.status_code == 422 and r.json()["details"]["missing"] == ["pilot_duration_days"]
    op.put(f"/api/admin/legal/orgs/{org}/contract-fields", json={"reason": REASON, "fields": {"pilot_duration_days": 90}})
    p = t.post("/api/legal/contracts", json={"kind": "pilot_agreement", "language": "en", **LOVABLE}).json()
    assert t.post(f"/api/legal/contracts/{p['contract_id']}/sign", json={"sha256": p["sha256"], "signatory": SIGNER}).status_code == 200
    assert t.get("/api/legal/status").json()["ready"] is False
    op.post(f"/api/admin/legal/contracts/{p['contract_id']}/countersign",
            json={"reason": REASON, "signatory_name": "Lars", "confirm": f"COUNTERSIGN {p['contract_id']}"})
    assert t.get("/api/legal/status").json()["ready"] is True
    cat = {x["ui_key"]: x for x in t.get("/api/legal/catalog?language=en").json()["items"]}
    assert cat["dpa"]["contract_status"] == "countersigned" and cat["dpa"]["accepted"] is True
    # Gate erfüllt: Freischaltung möglich (bestehende Bedingungen gelten weiter)
    assert op.post(f"{base}/marketing", json={"reason": REASON, "enabled": True, "approved_by": "Lars"}).status_code == 409   # confirm fehlt
    assert op.post(f"{base}/marketing", json={"reason": REASON, "enabled": True, "approved_by": "Lars",
                                              "confirm": f"MARKETING {org}"}).status_code == 200
    assert op.post(f"{base}/sending-mode", json={"reason": REASON, "mode": "live", "approved_by": "Lars",
                                                 "confirm": f"LIVE {org}"}).status_code == 200
    # Beendigung macht legal_ready falsch, ändert aber nichts rückwirkend am Modus
    r = op.post(f"/api/admin/legal/contracts/{k['contract_id']}/terminate", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["status"] == "terminated"
    assert op.post(f"/api/admin/legal/contracts/{k['contract_id']}/terminate", json={"reason": REASON}).status_code == 409
    assert t.get("/api/legal/status").json()["ready"] is False
    assert su.execute("SELECT sending_mode FROM ccm.orgs WHERE org_id = %s", (org,)).fetchone()["sending_mode"] == "live"
    # Betreiberansichten
    assert any(x["org_id"] == org for x in op.get("/api/admin/legal/orgs").json()["items"])
    assert {c["kind"] for c in op.get(f"/api/admin/legal/contracts?org_id={org}").json()["items"]} == {"avv", "pilot_agreement"}
    assert op.get("/api/admin/legal/contracts?status=wild").status_code == 422
    assert t.get("/api/legal/contracts").json()["items"][0]["org_id"] == org
    assert api(make_org(su, f"lx-{uuid.uuid4().hex[:6]}")).get(f"/api/legal/contracts/{k['contract_id']}").status_code == 404


def test_org_terms(su, api, opc):
    op = opc()
    o = make_org(su, f"lt-{uuid.uuid4().hex[:6]}")
    t = api(o)
    pdf = b"%PDF-1.4\n% Test\n"
    r = op.post(f"/api/admin/legal/orgs/{o['org']}/terms",
                json={"reason": REASON, "kind": "pilot_terms", "applies_to": "pilot_agreement", "title": "90 Tage Pilot (Vorschlag)",
                      "version": "0.1.0", "body_markdown": "Kostenfrei 90 Tage – Vorschlag.", "pdf_base64": base64.b64encode(pdf).decode()})
    assert r.status_code == 201, r.text
    term = r.json()
    assert term["status"] == "draft" and term["has_pdf"] is True
    assert op.post(f"/api/admin/legal/orgs/{o['org']}/terms", json={"reason": REASON, "kind": "annex", "title": "X", "version": "1.0.0",
                                                                   "pdf_base64": base64.b64encode(b"kein pdf").decode()}).status_code == 422
    assert t.get("/api/legal/terms").json()["items"] == []                      # Entwurf unsichtbar
    tid = term["term_id"]
    for s in ("review", "approved"):
        assert op.post(f"/api/admin/legal/terms/{tid}/status", json={"reason": REASON, "status": s}).status_code == 200
    assert op.post(f"/api/admin/legal/terms/{tid}/status", json={"reason": REASON, "status": "published"}).status_code == 409
    r = op.post(f"/api/admin/legal/terms/{tid}/status", json={"reason": REASON, "status": "published", "confirm": f"PUBLISH {tid}"})
    assert r.status_code == 200 and r.json()["status"] == "published"
    assert [x["term_id"] for x in t.get("/api/legal/terms").json()["items"]] == [tid]
    r = t.get(f"/api/legal/terms/{tid}/pdf")
    assert r.status_code == 200 and r.content == pdf
    with pytest.raises(psycopg.Error):
        su.execute("UPDATE ccm.legal_org_terms SET body_markdown = 'neu' WHERE term_id = %s", (tid,))
    assert api(make_org(su, f"ly-{uuid.uuid4().hex[:6]}")).get(f"/api/legal/terms/{tid}/pdf").status_code == 404


# ------------------------------------------------------------------ Vorfälle, Betreiberzugriffe, Support-Zugriff
def test_incidents_operator_access_support(su, api, opc, monkeypatch):
    from datetime import datetime, timedelta, timezone
    det = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=4)
    op = opc()
    o = make_org(su, f"li-{uuid.uuid4().hex[:6]}")
    t = api(o)
    r = op.post("/api/admin/legal/incidents", json={"reason": REASON, "title": "Fehlzustellung", "severity": "high",
                                                     "affected_orgs": [o["org"]], "risk": "risk",
                                                     "detected_at": det.isoformat(), "customer_notice": "Hinweis an Kunden"})
    assert r.status_code == 201, r.text
    inc = r.json()
    assert datetime.fromisoformat(inc["authority_deadline_at"]) == det + timedelta(hours=72) and inc["authority_overdue"] is True
    assert op.post("/api/admin/legal/incidents", json={"reason": REASON, "title": "X", "affected_orgs": ["gibt-es-nicht"]}).status_code == 422
    assert t.get("/api/legal/incidents").json()["items"] == []                # nichts automatisch an Kunden
    n = f"/api/admin/legal/incidents/{inc['incident_id']}/notice"
    assert op.post(n, json={"reason": REASON, "confirm": "x"}).status_code == 409
    assert op.post(n, json={"reason": REASON, "confirm": f"NOTICE {inc['incident_id']}"}).status_code == 200
    assert op.post(n, json={"reason": REASON, "confirm": f"NOTICE {inc['incident_id']}"}).status_code == 409
    items = t.get("/api/legal/incidents").json()["items"]
    assert len(items) == 1 and items[0]["notice"] == "Hinweis an Kunden" and "description" not in items[0]
    p = f"/api/admin/legal/incidents/{inc['incident_id']}"
    assert op.patch(p, json={"reason": REASON, "customer_notice": "anders"}).status_code == 409
    r = op.patch(p, json={"reason": REASON, "authority_notified_at": (det + timedelta(days=2)).isoformat(), "status": "contained"})
    assert r.status_code == 200 and r.json()["authority_overdue"] is False
    assert any(i["incident_id"] == inc["incident_id"] for i in op.get("/api/admin/legal/incidents").json()["items"])
    # Meldefrist-Warnung (Betriebsereignis, kein Versand)
    r = op.post("/api/admin/legal/incidents", json={"reason": REASON, "title": "Verdacht", "affected_orgs": []})
    run_worker(monkeypatch)
    assert su.execute("SELECT report_warned_at FROM ccm.security_incidents WHERE incident_id = %s",
                      (r.json()["incident_id"],)).fetchone()["report_warned_at"] is None        # Frist noch weit
    assert su.execute("SELECT report_warned_at FROM ccm.security_incidents WHERE incident_id = %s",
                      (inc["incident_id"],)).fetchone()["report_warned_at"] is None              # Behörde schon gemeldet
    # Betreiberzugriffe für die Organisation sichtbar (ohne Namen)
    op.get(f"/api/admin/legal/orgs/{o['org']}")
    op.get(f"/api/admin/legal/orgs/{o['org']}")
    acc = t.get("/api/legal/operator-access").json()
    assert any(x["action"] == "admin.view.legal_org" for x in acc["items"]) and acc["support_content_access"] is False
    assert all("operator" not in x for x in acc["items"])
    assert t.get("/api/legal/operator-access?limit=1").json()["next_cursor"]
    # Support-Zugriff: befristete Zustimmung, widerrufbar
    assert t.put("/api/legal/support-access", json={"enabled": True, "reason": "x", "hours": 24}).status_code == 422
    r = t.put("/api/legal/support-access", json={"enabled": True, "reason": "Fehleranalyse Ticket 12", "hours": 24})
    assert r.status_code == 200 and r.json()["active"]["reason"] == "Fehleranalyse Ticket 12"
    assert t.get("/api/legal/operator-access").json()["support_content_access"] is True
    assert op.get(f"/api/admin/legal/orgs/{o['org']}").json()["support_content_access"] is True
    r = t.put("/api/legal/support-access", json={"enabled": False})
    assert r.status_code == 200 and r.json()["active"] is None and len(r.json()["history"]) == 1
    assert t.get("/api/legal/support-access").json()["active"] is None


def test_admin_dsr_overview_and_deadlines(su, api, opc):
    op, ro = opc(), opc("operator_readonly")
    r = op.put("/api/admin/legal/dsr-deadlines/vn", json={"reason": REASON, "days": 30, "note": "Dekret 13: rechtlich prüfen"})
    assert r.status_code == 200 and r.json()["days"] == 30
    assert op.put("/api/admin/legal/dsr-deadlines/vn", json={"reason": REASON, "days": 120}).status_code == 422
    assert ro.put("/api/admin/legal/dsr-deadlines/vn", json={"reason": REASON, "days": 20}).status_code == 403
    d = op.get("/api/admin/legal/dsr").json()
    assert {x["jurisdiction"] for x in d["deadlines"]} >= {"eu", "vn", "other"}
