"""Ende-zu-Ende-Abläufe: vollständige Benutzerwege über die HTTP-API (wie die Oberfläche sie geht), danach echte Worker-Runden
(Rolle ccm_worker) und Prüfung von Endzustand, Protokoll und Statistik. Beschreibung je Ablauf: docs/E2E-TESTS.md.

Sicherheit: nur Wegwerf-Mandanten, Adressen auf example.org/*.test, Mandanten im Modus internal_only mit festen Testempfängern.
Resend und Virenscanner sind gemockt (monkeypatch, siehe e2e_helpers.Worker) – kein Netz, kein echter Versand. Jeder Ablauf
prüft: im Testmodus nichts an Nicht-Testempfänger, im gesperrten Modus gar nichts, kein Idempotency-Key doppelt."""
from __future__ import annotations

import base64
import os
import time
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from .e2e_helpers import (EICAR, REASON, WEBHOOK_SECRET, Worker, assert_audit_clean, audit_actions, codes, csv_rows, err, idem,
                          link, lock_all_orgs, member, new_contact, new_org, ok, operator, path_of, public_client, webhook)

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())


@pytest.fixture(autouse=True)
def _isolated(su, monkeypatch):
    """Vorher und nachher alle Mandanten sperren: globale Worker-Funktionen (claim_jobs …) sehen nur die Mandanten dieses Tests."""
    lock_all_orgs(su)
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.delenv("CCM_ADMIN_ALLOW_NO_MFA", raising=False)
    yield
    lock_all_orgs(su)


@pytest.fixture()
def wk(su, monkeypatch):
    return Worker(su, monkeypatch)


def _op(su, org: str, action: str, **body):
    """Betreiberaktion mit Begründung; Limits werden per PATCH geändert, alles andere per POST."""
    method = "patch" if action == "limits" else "post"
    return getattr(operator(su), method)(f"/api/admin/orgs/{org}/{action}", json={"reason": REASON, **body})


# =====================================================================================================
# 1  Kontaktimport
# =====================================================================================================
def test_e2e_contact_import(su, api, wk):
    o = new_org(su, "imp")
    org = o["org"]
    owner = api(o)
    viewer = member(su, o, "viewer")
    csv1 = ("E-Mail;Vorname;Nachname;Sprache;Tags\n"
            "anna@example.org;Anna;Muster;de;mitglied|vorstand\n"
            "kein-email;Bad;Row;;\n"
            "ANNA@example.org;Doppelt;Row;;\n"
            "bert@example.org;=1+2;@SUM(A1);en;mitglied\n"
            "carl@example.org;Carl;+49 Formel;vi;\n").encode()

    # Hochladen: nur mit Recht contacts.import; Antwort mit Spalten, Vorschlag und Stichprobe (Vorschau)
    err(viewer.post("/api/contacts/imports", files={"file": ("liste.csv", csv1, "text/csv")}), 403, "forbidden")
    err(owner.post("/api/contacts/imports", files={"file": ("x.csv", b"Name;Ort\nA;B\n", "text/csv")}), 422, "csv_no_email_column")
    err(owner.post("/api/contacts/imports", files={"file": ("x.csv", b"\xff\xfe\x00bad", "text/csv")}), 422, "csv_invalid")
    imp = ok(owner.post("/api/contacts/imports", files={"file": ("liste.csv", csv1, "text/csv")}), 201)
    assert imp["status"] == "uploaded" and imp["row_count"] == 5 and imp["columns"] == ["E-Mail", "Vorname", "Nachname", "Sprache", "Tags"]
    m = imp["suggested_mapping"]
    assert m == {"E-Mail": "email", "Vorname": "first_name", "Nachname": "last_name", "Sprache": "locale", "Tags": "tags"}
    assert len(imp["sample"]) == 5 and imp["sample"][1]["E-Mail"] == "kein-email"
    assert ok(owner.get(f"/api/contacts/imports/{imp['import_id']}"))["status"] == "uploaded"

    # Zuordnung prüfen: genau eine E-Mail-Spalte, Pflichtangaben Beziehung + Herkunft
    url = f"/api/contacts/imports/{imp['import_id']}/commit"
    body = {"mapping": m, "relationship": "member", "source_note": "Mitgliederliste 2026", "tags": ["import-2026"]}
    err(owner.post(url, json={**body, "source_note": ""}), 422, "invalid")
    err(owner.post(url, json={**body, "relationship": "boss"}), 422, "invalid")
    r = err(owner.post(url, json={**body, "mapping": {**m, "Vorname": "email"}}), 422, "invalid")
    assert r["details"]["fields"]["mapping"] == "exactly_one_email"
    assert su.execute("SELECT count(*) AS n FROM ccm.contacts WHERE org_id = %s", (org,)).fetchone()["n"] == 0   # nichts übernommen

    # Übernehmen: Zeilenfehler (ungültig, doppelt) übersprungen, Formeln entschärft
    res = ok(owner.post(url, json=body))
    assert res["status"] == "committed"
    assert res["result"]["created"] == 3 and res["result"]["skipped"] == 2 and res["result"]["updated"] == 0
    assert res["result"]["errors"] == [{"row": 3, "code": "email_invalid"}, {"row": 4, "code": "duplicate_in_file"}]
    err(owner.post(url, json=body), 409, "import_already_committed")
    lst = ok(owner.get("/api/contacts?tag=import-2026"))
    assert lst["total"] == 3
    by = {c["email"]: c for c in lst["items"]}
    assert set(by) == {"anna@example.org", "bert@example.org", "carl@example.org"}
    assert by["anna@example.org"]["tags"] == ["import-2026", "mitglied", "vorstand"] and by["anna@example.org"]["locale"] == "de"
    assert by["bert@example.org"]["first_name"] == "1+2" and by["bert@example.org"]["last_name"] == "SUM(A1)"
    assert by["carl@example.org"]["last_name"] == "49 Formel" and by["carl@example.org"]["relationship"] == "member"
    assert all(c["marketing_consent"]["status"] == "none" for c in lst["items"])     # Import erteilt nie eine Einwilligung

    # Gruppe zuweisen (Gruppen kommen nicht aus der Datei, sondern im nächsten Schritt der Oberfläche)
    g = ok(owner.post("/api/contact-groups", json={"name": "Neumitglieder 2026"}), 201)
    added = ok(owner.post(f"/api/contact-groups/{g['group_id']}/members", json={"contact_ids": [c["contact_id"] for c in lst["items"]]}))
    assert added == {"added": 3, "already_member": 0, "not_found": 0}
    assert ok(owner.get(f"/api/contact-groups/{g['group_id']}"))["member_count"] == 3

    # Kontingent zählt die Kontakte
    assert ok(owner.get("/api/org/plan"))["quotas"]["contacts"]["used"] == 3

    # Erneuter Import: aktualisiert statt zu verdoppeln (nur leere Felder füllen, Tags ergänzen)
    csv2 = b"email,first_name,last_name,tags\nAnna@Example.org,Anna,Neu,neu\ndora@example.org,Dora,,\n"
    imp2 = ok(owner.post("/api/contacts/imports", files={"file": ("update.csv", csv2, "text/csv")}), 201)
    res2 = ok(owner.post(f"/api/contacts/imports/{imp2['import_id']}/commit",
                         json={"mapping": imp2["suggested_mapping"], "relationship": "member", "source_note": "Nachtrag",
                               "tags": ["import-2026"], "update_existing": True}))
    assert res2["result"] == {"created": 1, "updated": 1, "unchanged": 0, "skipped": 0, "errors": []}
    anna = ok(owner.get("/api/contacts?q=anna@example.org"))["items"]
    assert len(anna) == 1 and anna[0]["last_name"] == "Muster" and "neu" in anna[0]["tags"]
    assert ok(owner.get("/api/contacts"))["total"] == 4

    # Kontingent greift beim Übernehmen (nur neue Adressen zählen): Tarif mit max. 5 Kontakten
    plan = f"e2e-{uuid.uuid4().hex[:8]}"
    su.execute("""INSERT INTO ccm.plans(plan_id, name, monthly_cap, features, max_contacts)
                  SELECT %s, 'E2E klein', monthly_cap, features, 5 FROM ccm.plans WHERE plan_id = 'pilot'""", (plan,))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (plan, org))
    csv3 = b"email\nneu1@example.org\nneu2@example.org\nanna@example.org\n"
    imp3 = ok(owner.post("/api/contacts/imports", files={"file": ("zu-viele.csv", csv3, "text/csv")}), 201)
    q = err(owner.post(f"/api/contacts/imports/{imp3['import_id']}/commit",
                       json={"mapping": imp3["suggested_mapping"], "relationship": "member", "source_note": "Zu viele"}), 429, "limit_reached")
    assert q["details"]["kind"] == "contacts" and q["details"]["limit"] == 5 and q["details"]["used"] == 4 and q["details"]["adding"] == 2
    assert ok(owner.get(f"/api/contacts/imports/{imp3['import_id']}"))["status"] == "uploaded"        # bleibt offen
    assert owner.delete(f"/api/contacts/imports/{imp3['import_id']}").status_code == 204             # verwerfen
    assert ok(owner.get("/api/contacts"))["total"] == 4

    # Export und Rückimport (Round-Trip): gleiche Datei wieder einlesen ändert die Anzahl nicht
    ex = owner.get("/api/contacts/export/csv?tag=import-2026")
    assert ex.status_code == 200 and ex.headers["content-type"].startswith("text/csv") and ex.content.startswith(b"\xef\xbb\xbf")
    rows = csv_rows(ex.content)
    assert {r["email"] for r in rows} == {"anna@example.org", "bert@example.org", "carl@example.org", "dora@example.org"}
    assert next(r for r in rows if r["email"] == "anna@example.org")["tags"] == "import-2026|mitglied|neu|vorstand"
    err(viewer.get("/api/contacts/export/csv"), 403, "forbidden")
    imp4 = ok(owner.post("/api/contacts/imports", files={"file": ("export.csv", ex.content, "text/csv")}), 201)
    assert {k: v for k, v in imp4["suggested_mapping"].items() if v != "ignore"} == \
        {"email": "email", "first_name": "first_name", "last_name": "last_name", "salutation": "salutation",
         "organisation": "organisation", "locale": "locale", "tags": "tags"}
    res4 = ok(owner.post(f"/api/contacts/imports/{imp4['import_id']}/commit",
                         json={"mapping": imp4["suggested_mapping"], "relationship": "member", "source_note": "Rückimport Export",
                               "update_existing": True}))
    assert res4["result"]["created"] == 0 and res4["result"]["updated"] == 4 and res4["result"]["skipped"] == 0
    assert ok(owner.get("/api/contacts"))["total"] == 4
    assert ok(owner.get("/api/org/plan"))["quotas"]["contacts"]["used"] == 4

    # Protokoll: Hochladen, Übernehmen, Export – ohne Adressen
    items = audit_actions(owner)
    acts = [i["action"] for i in items]
    assert acts.count("import.uploaded") == 4 and acts.count("import.committed") == 3 and "contacts.exported" in acts
    assert_audit_clean(items)
    # Import löst keinen Versand aus
    wk.watch(o)
    assert wk.run(1).for_org(org) == []


# =====================================================================================================
# 2  Empfängerauswahl
# =====================================================================================================
def test_e2e_recipient_selection(su, api, wk):
    tests = ["sa@example.org", "sb@example.org", "sc@example.org", "sd@example.org", "se@example.org", "sg@example.org"]
    o = new_org(su, "sel", test_recipients=tests)
    org = o["org"]
    owner = api(o)
    assert ok(_op(su, org, "marketing", enabled=True, approved_by="E2E", confirm=f"MARKETING {org}"))
    ok(owner.patch("/api/org/settings", json={"legal_name": "Netzwerk e.V.", "legal_address": "Hauptstr. 1, 10115 Berlin"}))
    g = ok(owner.post("/api/contact-groups", json={"name": "Vorstand"}), 201)["group_id"]
    note = {"method": "form", "text_version": "nl-v1", "note": "Papierformular Mitgliederversammlung"}
    k = {}
    for email, tags, consent in (("sa@example.org", ["vip"], True), ("sb@example.org", ["news"], True), ("sc@example.org", [], True),
                                 ("sd@example.org", ["vip"], False), ("se@example.org", ["vip"], True),
                                 ("sf@example.org", ["vip"], True), ("sg@example.org", ["other"], True)):
        k[email] = new_contact(owner, email, first_name=email[:2].upper(), tags=tags)["contact_id"]
        if consent:
            ok(owner.post(f"/api/contacts/{k[email]}/consents", json=note), 201)
    ok(owner.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [k["sc@example.org"]]}))
    sup = ok(owner.post("/api/suppressions", json={"email": "se@example.org", "scope": "marketing"}), 201)
    assert sup["created"] is True

    # Regelbaukasten: Vorschau eines Segments (Tags ODER Gruppe)
    definition = {"op": "any", "rules": [{"field": "tags", "operator": "has_any", "value": ["vip"]},
                                         {"field": "group", "operator": "in_any", "value": [g]}]}
    err(owner.post("/api/segments/preview", json={"definition": {"op": "any", "rules": [{"field": "tags", "operator": "nope"}]}}),
        422, "invalid")
    pv = ok(owner.post("/api/segments/preview", json={"definition": definition}))
    assert pv["count"] == 5 and pv["marketing_eligible"] == 3          # sa, sc, sd, se, sf; ohne Einwilligung/abgemeldet nicht
    seg = ok(owner.post("/api/segments", json={"name": "VIP oder Vorstand", "definition": definition}), 201)
    assert seg["snapshot"]["count"] == 5

    # Zielgruppen-Zusammenfassung: Gruppen + Tags (Einwilligung/Sperre, Testmodus)
    a = ok(owner.post("/api/campaigns/audience/preview", json={"group_ids": [g], "tags": ["vip", "news"]}))
    assert a["matching"] == 6 and a["eligible"] == 4 and a["excluded_no_consent_or_suppressed"] == 2
    assert a["recipient_count"] == 3 and a["excluded_test_mode"] == 1 and a["sending_mode"] == "internal_only"
    assert sorted(x["email"] for x in a["sample"]) == ["sa@example.org", "sb@example.org", "sc@example.org"]
    s = ok(owner.post("/api/campaigns/audience/preview", json={"segment_ids": [seg["segment_id"]]}))
    assert (s["matching"], s["eligible"], s["recipient_count"], s["excluded_test_mode"]) == (5, 3, 2, 1)
    both = ok(owner.post("/api/campaigns/audience/preview", json={"segment_ids": [seg["segment_id"]], "tags": ["news"]}))
    assert both["recipient_count"] == 3                                  # Vereinigung Segment ∪ Tag
    nobody = ok(owner.post("/api/campaigns/audience/preview", json={}))
    assert nobody["recipient_count"] == 0 and nobody["matching"] == 0   # keine Auswahl = niemand, nie „alle Kontakte“
    err(owner.post("/api/campaigns/audience/preview", json={"group_ids": ["kein-uuid"]}), 422, "invalid")

    # Leere Zielgruppe blockiert (audience_required) – Prüfung und Versand
    empty = ok(owner.post("/api/campaigns", json={"name": "Ohne Zielgruppe", "subject": "Hallo", "body_html": "<p>Hallo</p>"}), 201)
    chk = ok(owner.post(f"/api/campaigns/{empty['campaign_id']}/check"))
    assert "audience_required" in codes(chk["blockers"]) and chk["recipient_count"] == 0
    r = err(owner.post(f"/api/campaigns/{empty['campaign_id']}/send", headers=idem(),
                       json={"confirm": {"version": empty["version"], "recipient_count": 0}}), 422, "send_blocked")
    assert "audience_required" in codes(r["details"]["blockers"])

    # Gültige Auswahl: Prüfung entspricht der Vorschau
    camp = ok(owner.post("/api/campaigns", json={"name": "Auswahl", "subject": "Hallo {{first_name}}", "body_html": "<p>Hallo</p>",
                                                 "audience": {"segment_ids": [seg["segment_id"]], "tags": ["news"]}}), 201)
    chk = ok(owner.post(f"/api/campaigns/{camp['campaign_id']}/check"))
    assert chk["blockers"] == [] and chk["recipient_count"] == 3
    assert chk["audience"]["excluded_test_mode"] == 1 and chk["audience"]["excluded_no_consent_or_suppressed"] == 2
    # Segment in Verwendung lässt sich nicht löschen
    err(owner.delete(f"/api/segments/{seg['segment_id']}"), 409, "segment_in_use")
    wk.watch(o)
    assert wk.run(1).for_org(org) == []                                 # Auswahl/Prüfung senden nie


# =====================================================================================================
# 3  Reguläre Nachricht (einzeln, personalisiert)
# =====================================================================================================
def test_e2e_regular_message(su, api, wk):
    o = new_org(su, "msg", test_recipients=["lan@example.org", "minh@example.org", "lan2@example.org"])
    org = o["org"]
    owner = api(o)
    sender = member(su, o, "sender", "Sachbearbeitung")
    viewer = member(su, o, "viewer", "Lesend")
    wk.watch(o)
    lan = new_contact(owner, "lan@example.org", first_name="Lan")["contact_id"]
    minh = new_contact(owner, "minh@example.org")["contact_id"]                  # ohne Vorname -> Platzhalter fehlt
    ext = new_contact(owner, "extern@example.org", first_name="Extern")["contact_id"]

    # Entwurf (Sachbearbeitung)
    m = ok(sender.post("/api/messages", json={"mode": "individual"}), 201)
    mid = m["message_id"]
    err(viewer.post("/api/messages", json={"mode": "individual"}), 403, "forbidden")
    m = ok(sender.patch(f"/api/messages/{mid}", json={
        "version": m["version"], "classification": "regular", "declaration_regular": True,
        "subject": "Termin für {{first_name}}", "body_html": "<p>Hallo {{first_name}}, anbei die Agenda.</p><script>x()</script>",
        "recipients": {"contact_ids": [lan, minh, ext]}}))
    assert "<script" not in m["body_html"] and m["recipients"]["resolved_count"] == 3
    err(sender.patch(f"/api/messages/{mid}", json={"version": 1, "subject": "alt"}), 409, "version_conflict")

    # Anhänge: Prüfung auf Viren (Status pending -> clean/infected durch den Worker)
    err(sender.post("/api/attachments", files={"file": ("tool.exe", b"MZ", "application/octet-stream")}), 415, "file_type_not_allowed")
    err(sender.post("/api/attachments", files={"file": ("fake.pdf", b"kein pdf", "application/pdf")}), 415, "file_type_not_allowed")
    pdf = ok(sender.post("/api/attachments", files={"file": ("agenda.pdf", b"%PDF-1.4\n% e2e\n", "application/pdf")}), 201)
    bad = ok(sender.post("/api/attachments", files={"file": ("eicar.txt", EICAR, "text/plain")}), 201)
    assert pdf["scan_status"] == "pending" and bad["scan_status"] == "pending"
    m = ok(sender.patch(f"/api/messages/{mid}", json={"version": m["version"], "attachment_ids": [pdf["attachment_id"], bad["attachment_id"]]}))
    chk = ok(sender.post(f"/api/messages/{mid}/check"))
    assert {"attachment_pending", "recipient_not_allowed_in_test_mode"} <= codes(chk["blockers"])
    notest = next(b for b in chk["blockers"] if b["code"] == "recipient_not_allowed_in_test_mode")
    assert notest["count"] == 1 and notest["sample"] == ["extern@example.org"]
    assert "placeholder_missing_values" in codes(chk["warnings"])
    wk.run(1)                                                                       # Virenprüfung (clamd gemockt)
    assert ok(sender.get(f"/api/attachments/{pdf['attachment_id']}"))["scan_status"] == "clean"
    assert ok(sender.get(f"/api/attachments/{bad['attachment_id']}"))["scan_status"] == "infected"
    err(sender.get(f"/api/attachments/{bad['attachment_id']}/download"), 409, "attachment_not_clean")
    chk = ok(sender.post(f"/api/messages/{mid}/check"))
    assert "attachment_infected" in codes(chk["blockers"]) and "attachment_pending" not in codes(chk["blockers"])

    # Testmodus: Nicht-Testempfänger blockiert mit klarem Code – auch beim Versuch zu senden
    conf = {"version": chk["version"], "recipient_count": 3, "classification": "regular", "accept_warnings": ["placeholder_missing_values"]}
    r = err(sender.post(f"/api/messages/{mid}/send", headers=idem(), json={"confirm": conf}), 422, "send_blocked")
    assert "recipient_not_allowed_in_test_mode" in codes(r["details"]["blockers"])

    # Korrigieren: nur Testempfänger, nur sauberer Anhang
    m = ok(sender.patch(f"/api/messages/{mid}", json={"version": chk["version"], "recipients": {"contact_ids": [lan, minh]},
                                                       "attachment_ids": [pdf["attachment_id"]]}))
    chk = ok(sender.post(f"/api/messages/{mid}/check"))
    assert chk["blockers"] == [] and chk["recipient_count"] == 2
    pv = ok(sender.post(f"/api/messages/{mid}/preview", json={"recipient_index": 0}))
    assert pv["subject"] == "Termin für Lan" and pv["recipient"] == "lan@example.org"
    conf = {"version": chk["version"], "recipient_count": 2, "classification": "regular"}
    r = err(sender.post(f"/api/messages/{mid}/send", headers=idem(), json={"confirm": conf}), 409, "confirm_mismatch")
    assert r["details"]["unaccepted_warnings"] == ["placeholder_missing_values"]
    err(viewer.post(f"/api/messages/{mid}/send", headers=idem(), json={"confirm": conf}), 403, "forbidden")
    err(sender.post(f"/api/messages/{mid}/send", headers={"Idempotency-Key": "nicht-uuid"}, json={"confirm": conf}), 422, "invalid")
    conf["accept_warnings"] = ["placeholder_missing_values"]
    key = idem()
    sent = ok(sender.post(f"/api/messages/{mid}/send", headers=key, json={"confirm": conf}), 202)
    assert sent["state"] == "queued" and sent["stats"]["total"] == 2
    again = ok(sender.post(f"/api/messages/{mid}/send", headers=key, json={"confirm": conf}), 202)   # Doppelklick: gleiche Antwort
    assert again["message_id"] == mid and again["state"] == "queued"
    err(sender.post(f"/api/messages/{mid}/send", headers=idem(), json={"confirm": conf}), 409, "already_sent")
    assert su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id = %s", (mid,)).fetchone()["n"] == 2

    # Worker sendet über (gemocktes) Resend
    box = wk.run()
    mails = box.for_org(org)
    assert sorted(x["to"][0] for x in mails) == ["lan@example.org", "minh@example.org"]
    p = box.to(org, "lan@example.org")[0]["payload"]
    assert p["subject"] == "Termin für Lan" and "Hallo Lan" in p["html"] and "<script" not in p["html"]
    assert p["attachments"][0]["filename"] == "agenda.pdf" and p["from"].endswith(f"<hallo@notify.{org}.test>")
    assert box.to(org, "lan@example.org")[0]["idem"].startswith("ccm-")
    assert wk.run(1).for_org(org) == mails                                          # nichts doppelt
    msg = ok(sender.get(f"/api/messages/{mid}"))
    assert msg["state"] == "sent" and msg["stats"]["by_status"] == {"sent": 2}
    assert mid in [x["message_id"] for x in ok(sender.get("/api/messages?folder=sent"))["items"]]

    # Zustellmeldungen (signierter Webhook): zugestellt bzw. harter Bounce -> Sperrliste
    pid_lan, pid_minh = box.to(org, "lan@example.org")[0]["id"], box.to(org, "minh@example.org")[0]["id"]
    pub = public_client()
    err(webhook(pub, "email.delivered", pid_lan, ["lan@example.org"], sign=False), 401, "invalid_signature")
    assert ok(webhook(pub, "email.delivered", pid_lan, ["lan@example.org"]))["ok"] is True
    assert ok(webhook(pub, "email.bounced", pid_minh, ["minh@example.org"], bounce={"type": "Permanent", "subType": "General"}))["ok"]
    rc = {x["email"]: x for x in ok(sender.get(f"/api/messages/{mid}/recipients"))["items"]}
    assert rc["lan@example.org"]["status"] == "delivered" and "delivered" in [e["type"] for e in rc["lan@example.org"]["events"]]
    assert rc["minh@example.org"]["status"] == "bounced"
    assert ok(owner.get(f"/api/contacts/{minh}"))["suppressed"]["reason"] == "hard_bounce"
    supp = ok(owner.get("/api/suppressions?reason=hard_bounce"))
    assert supp["total"] == 1 and supp["items"][0]["removable"] is False
    lst = ok(sender.get("/api/messages?folder=sent"))["items"]
    assert next(x for x in lst if x["message_id"] == mid)["delivered"] == 1

    # Limit je Person und Stunde (Betreiber setzt 2): zweite Aktion geht, dritte wird abgewiesen
    ok(_op(su, org, "limits", limits={"per_user_hourly_sends": 2}))

    def quick(c, cid, subject):
        d = ok(c.post("/api/messages", json={"mode": "individual"}), 201)
        d = ok(c.patch(f"/api/messages/{d['message_id']}", json={"version": d["version"], "classification": "regular",
                                                                 "declaration_regular": True, "subject": subject,
                                                                 "body_html": "<p>Kurz</p>", "recipients": {"contact_ids": [cid]}}))
        return d["message_id"], c.post(f"/api/messages/{d['message_id']}/send", headers=idem(), json={
            "confirm": {"version": d["version"], "recipient_count": 1, "classification": "regular"}})
    lan2 = new_contact(owner, "lan2@example.org", first_name="Lan")["contact_id"]
    m2, r2 = quick(sender, lan2, "Zweite")
    assert r2.status_code == 202, r2.text
    m3, r3 = quick(sender, lan, "Dritte")
    lim_ = err(r3, 429, "limit_reached")
    assert lim_["details"]["limit"] == "user_rate"
    assert ok(sender.get(f"/api/messages/{m3}"))["state"] == "draft"
    m4, r4 = quick(owner, lan, "Vom Inhaber")                                      # Limit gilt je Person
    assert r4.status_code == 202, r4.text

    # Gesperrt: offene Jobs bleiben liegen, gar nichts geht an Resend, neue Versuche werden abgewiesen
    ok(_op(su, org, "sending-mode", mode="locked"))
    before = len(box.for_org(org))
    wk.run()
    assert len(box.for_org(org)) == before
    assert ok(owner.get(f"/api/messages/{m2}"))["state"] == "queued"
    assert "sending_locked" in codes(ok(owner.post(f"/api/messages/{m3}/check"))["blockers"])
    # wieder Testmodus: die liegengebliebenen Nachrichten gehen raus
    ok(_op(su, org, "sending-mode", mode="internal_only"))
    wk.run()
    assert sorted(x["payload"]["subject"] for x in box.for_org(org)[before:]) == ["Vom Inhaber", "Zweite"]

    box.assert_only_test_recipients(o)
    box.assert_no_duplicates()
    items = audit_actions(owner)
    assert [i["action"] for i in items].count("message.queued") == 3
    assert_audit_clean(items)
    use = ok(owner.get("/api/org/usage"))
    assert use["today"]["sent"] == 4


# =====================================================================================================
# 4  Newsletter
# =====================================================================================================
def test_e2e_newsletter(su, api, wk):
    o = new_org(su, "nl", test_recipients=["nl-a@example.org", "nl-b@example.org", "nl-none@example.org"])
    org = o["org"]
    owner = api(o)
    editor = member(su, o, "sender", "Redaktion")
    wk.watch(o)
    pub = public_client()
    ids = {}
    for e, first in (("nl-a@example.org", "Anh"), ("nl-b@example.org", "Binh"), ("nl-none@example.org", "Nga"),
                     ("outsider@example.org", "Out")):
        ids[e] = new_contact(owner, e, first_name=first, tags=["newsletter"], locale="de")["contact_id"]

    # Marketing ist standardmäßig gesperrt
    f = ok(owner.get("/api/campaigns/features"))
    assert f["enabled"] is False and f["reason"] == "marketing_requires_consent" and f["legal_info_complete"] is False
    camp = ok(editor.post("/api/campaigns", json={"name": "Dezember-News", "subject": "Neuigkeiten für {{first_name}}",
                                                  "preheader": "Kurz notiert", "body_html": "<p>Hallo {{first_name}}</p>",
                                                  "audience": {"tags": ["newsletter"]}}), 201)
    cid = camp["campaign_id"]
    chk = ok(owner.post(f"/api/campaigns/{cid}/check"))
    assert {"marketing_locked", "legal_info_missing"} <= codes(chk["blockers"])
    err(owner.post(f"/api/campaigns/{cid}/send", headers=idem(), json={"confirm": {"version": camp["version"], "recipient_count": 0}}),
        403, "marketing_locked")
    err(owner.post(f"/api/campaigns/{cid}/test", json={}), 403, "marketing_locked")
    err(editor.post(f"/api/campaigns/{cid}/send", headers=idem(), json={"confirm": {"version": 1, "recipient_count": 0}}), 403, "forbidden")

    # Einwilligung per Double-Opt-in über die öffentliche Seite /c (nur Testempfänger im Testmodus)
    r = err(owner.post(f"/api/contacts/{ids['outsider@example.org']}/consents/double-opt-in", json={"text_version": "nl-2026-12"}),
            422, "send_blocked")
    assert r["details"]["blockers"][0]["code"] == "recipient_not_allowed_in_test_mode"
    for e in ("nl-a@example.org", "nl-b@example.org"):
        d = ok(owner.post(f"/api/contacts/{ids[e]}/consents/double-opt-in", json={"text_version": "nl-2026-12"}), 202)
        assert d["locale"] == "de"
    err(owner.post(f"/api/contacts/{ids['nl-a@example.org']}/consents/double-opt-in", json={"text_version": "nl-2026-12"}),
        429, "rate_limited")
    box = wk.run()
    for e in ("nl-a@example.org", "nl-b@example.org"):
        doi = box.to(org, e)
        assert len(doi) == 1 and doi[0]["idem"].startswith("ccm-sys-")
        c_path = path_of(link(doi[0]["payload"]["text"], r"https://\S+/c/[a-z0-9-]+/[A-Za-z0-9_-]+"))
        assert c_path.startswith(f"/c/{org}/")
        g = pub.get(c_path)
        assert g.status_code == 200 and "<script" not in g.text
        assert ok(owner.get(f"/api/contacts/{ids[e]}/consents"))["current"]["status"] == "pending"     # GET bestätigt nicht
        assert pub.post(c_path, data={"lang": "de"}).status_code == 200
        v = ok(owner.get(f"/api/contacts/{ids[e]}/consents"))
        assert v["current"]["status"] == "granted" and v["current"]["method"] == "double_opt_in" and v["marketing_allowed"] is True
    # Einwilligung des Außenstehenden auf Papier (Nachweis); im Testmodus trotzdem kein Versand an ihn
    ok(owner.post(f"/api/contacts/{ids['outsider@example.org']}/consents",
                  json={"method": "form", "text_version": "nl-2026-12", "note": "Unterschrift Infostand"}), 201)

    # Betreiber schaltet Marketing frei (mit Bestätigungstext), Organisation ergänzt das Impressum
    err(_op(su, org, "marketing", enabled=True, approved_by="E2E"), 409, "confirm_mismatch")
    ok(_op(su, org, "marketing", enabled=True, approved_by="E2E", confirm=f"MARKETING {org}"))
    ok(owner.patch("/api/org/settings", json={"legal_name": "Netzwerk e.V.", "legal_address": "Hauptstr. 1, 10115 Berlin"}))
    f = ok(owner.get("/api/campaigns/features"))
    assert f["enabled"] is True and f["legal_info_complete"] is True and f["sending_mode"] == "internal_only"

    # Zielgruppe als Segment, Vorschau mit Pflichtfußzeile
    seg = ok(editor.post("/api/segments", json={"name": "Newsletter", "definition": {
        "op": "all", "rules": [{"field": "tags", "operator": "has_any", "value": ["newsletter"]}]}}), 201)
    camp = ok(editor.patch(f"/api/campaigns/{cid}", json={"version": camp["version"], "audience": {"segment_ids": [seg["segment_id"]]}}))
    pv = ok(editor.post(f"/api/campaigns/{cid}/preview", json={}))
    assert pv["subject"].startswith("Neuigkeiten für ") and "Abmelden" in pv["html"] and "Netzwerk e.V." in pv["html"]
    assert pv["legal_info_complete"] is True

    # Testversand nur an Testempfänger; ändert den Entwurf nicht
    r = err(editor.post(f"/api/campaigns/{cid}/test", json={"emails": ["outsider@example.org"]}), 422, "send_blocked")
    assert "recipient_not_allowed_in_test_mode" in codes(r["details"]["blockers"])
    assert ok(editor.post(f"/api/campaigns/{cid}/test", json={"emails": ["nl-a@example.org"]}), 202)["queued"] == 1
    n0 = len(box.for_org(org))
    wk.run()
    test_mail = box.for_org(org)[n0:]
    assert len(test_mail) == 1 and test_mail[0]["to"] == ["nl-a@example.org"]
    assert test_mail[0]["payload"]["subject"] == "[Test] Neuigkeiten für Anh"
    assert ok(owner.get(f"/api/campaigns/{cid}"))["status"] == "draft"

    # Prüfen: Einwilligung + Testmodus filtern
    chk = ok(owner.post(f"/api/campaigns/{cid}/check"))
    assert chk["blockers"] == [] and chk["recipient_count"] == 2
    assert chk["audience"] == {"matching": 4, "eligible": 3, "excluded_no_consent_or_suppressed": 1, "excluded_test_mode": 1}

    # Planen (Termin in der Zukunft) -> Worker startet erst zum Termin (Termin per Zeitstempel vorziehen)
    when = (datetime.now(timezone.utc) + timedelta(minutes=10)).replace(microsecond=0).isoformat()
    err(owner.post(f"/api/campaigns/{cid}/schedule", headers=idem(),
                   json={"send_at": when, "confirm": {"version": chk["version"], "recipient_count": 5}}), 409, "confirm_mismatch")
    key = idem()
    sch = ok(owner.post(f"/api/campaigns/{cid}/schedule", headers=key,
                        json={"send_at": when, "confirm": {"version": chk["version"], "recipient_count": 2}}), 202)
    assert sch["status"] == "scheduled" and sch["replay"] is False
    assert ok(owner.post(f"/api/campaigns/{cid}/schedule", headers=key,
                         json={"send_at": when, "confirm": {"version": chk["version"], "recipient_count": 2}}), 202)["replay"] is True
    n1 = len(box.for_org(org))
    wk.run(1)
    assert len(box.for_org(org)) == n1 and ok(owner.get(f"/api/campaigns/{cid}"))["status"] == "scheduled"
    su.execute("UPDATE ccm.campaigns SET scheduled_at = now() - interval '1 minute' WHERE campaign_id = %s", (cid,))
    wk.run()
    news = [x for x in box.for_org(org)[n1:]]
    assert sorted(x["to"][0] for x in news) == ["nl-a@example.org", "nl-b@example.org"]
    for x in news:
        h = x["payload"]["headers"]
        assert h["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and f"/u/{org}/marketing/" in h["List-Unsubscribe"]
        assert h["List-Unsubscribe"][1:-1] in x["payload"]["html"] and "Netzwerk e.V." in x["payload"]["text"]
        assert not x["payload"]["subject"].startswith("[Test]")
    c_ = ok(owner.get(f"/api/campaigns/{cid}"))
    assert c_["status"] == "sent" and c_["progress"]["sent"] == 2

    # Zustellung (Webhook) und Abmeldung per One-Click (RFC 8058) aus dem Header
    for x in news:
        ok(webhook(pub, "email.delivered", x["id"], x["to"]))
    unsub = path_of(next(x for x in news if x["to"] == ["nl-b@example.org"])["payload"]["headers"]["List-Unsubscribe"][1:-1])
    page = pub.get(unsub)
    assert page.status_code == 200 and "nl-b@example.org" not in page.text                         # Adresse maskiert
    assert ok(owner.get(f"/api/contacts/{ids['nl-b@example.org']}/consents"))["current"]["status"] == "granted"   # GET ändert nichts
    r = pub.post(unsub, content=b"List-Unsubscribe=One-Click", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200
    v = ok(owner.get(f"/api/contacts/{ids['nl-b@example.org']}/consents"))
    assert v["current"]["status"] == "withdrawn" and v["current"]["method"] == "unsubscribe" and v["marketing_allowed"] is False
    assert [s["scope"] for s in v["suppressions"]] == ["marketing"]
    assert pub.post(unsub, content=b"List-Unsubscribe=One-Click",
                    headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 200   # idempotent

    st = ok(owner.get(f"/api/campaigns/{cid}/stats?tz=UTC"))["totals"]
    assert (st["recipients"], st["sent"], st["delivered"], st["unsubscribes"], st["failed"]) == (2, 2, 2, 1, 0)
    rcp = {x["email"]: x["status"] for x in ok(owner.get(f"/api/campaigns/{cid}/recipients"))["items"]}
    assert rcp == {"nl-a@example.org": "delivered", "nl-b@example.org": "delivered"}          # Testversand nicht gezählt

    # Folgekampagne schließt die Abgemeldete aus
    dup = ok(owner.post(f"/api/campaigns/{cid}/duplicate"), 201)
    assert dup["status"] == "draft" and dup["audience"]["segment_ids"] == [seg["segment_id"]]
    chk2 = ok(owner.post(f"/api/campaigns/{dup['campaign_id']}/check"))
    assert chk2["recipient_count"] == 1 and chk2["blockers"] == []
    ok(owner.post(f"/api/campaigns/{dup['campaign_id']}/send", headers=idem(),
                  json={"confirm": {"version": dup["version"], "recipient_count": 1}}), 202)
    n2 = len(box.for_org(org))
    wk.run()
    assert [x["to"] for x in box.for_org(org)[n2:]] == [["nl-a@example.org"]]
    assert len(box.to(org, "nl-b@example.org")) == 2                       # nur Bestätigungsmail + erste Ausgabe
    assert box.to(org, "outsider@example.org") == [] and box.to(org, "nl-none@example.org") == []
    ov = ok(owner.get("/api/stats/overview?tz=UTC"))
    assert ov["campaigns"]["sent"] >= 3 and ov["all"]["totals"]["unsubscribes"] == 1

    box.assert_only_test_recipients(o)
    box.assert_no_duplicates()
    items = audit_actions(owner)
    acts = {i["action"] for i in items}
    assert {"campaign.created", "consent.doi_confirmed", "contact.unsubscribed"} <= acts
    assert_audit_clean(items)


# =====================================================================================================
# 5  Einladung zu einer Veranstaltung
# =====================================================================================================
def test_e2e_event_invitation(su, api, wk):
    from ccm import w_events
    tests = ["ev-a@example.org", "ev-b@example.org", "ev-c@example.org", "ev-s@example.org"]
    o = new_org(su, "ev", test_recipients=tests)
    org = o["org"]
    owner = api(o)
    wk.watch(o)
    pub = public_client()
    k = {}
    for e, tags in (("ev-a@example.org", ["club"]), ("ev-b@example.org", ["club"]), ("ev-c@example.org", []),
                    ("ev-s@example.org", ["club"]), ("ev-x@example.org", ["club"])):
        k[e] = new_contact(owner, e, first_name=e[3].upper(), tags=tags, locale="de")["contact_id"]
    g = ok(owner.post("/api/contact-groups", json={"name": "Vorstand"}), 201)["group_id"]
    ok(owner.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [k["ev-c@example.org"]]}))
    ok(owner.post("/api/suppressions", json={"email": "ev-s@example.org", "scope": "all"}), 201)
    ok(_op(su, org, "limits", limits={"per_user_hourly_sends": 1}))

    start = (datetime.now(timezone.utc) + timedelta(hours=23)).replace(microsecond=0)
    ev = ok(owner.post("/api/events", json={"title": "Jahresfeier", "description_html": "<p>Mit Musik</p>",
                                            "starts_at": start.isoformat(), "ends_at": (start + timedelta(hours=3)).isoformat(),
                                            "timezone": "Europe/Berlin", "location": "Vereinsheim", "capacity": 3,
                                            "allow_plus_ones": 0, "reminder_offsets": [24]}), 201)
    eid = ev["event_id"]
    inv = ok(owner.post(f"/api/events/{eid}/invitees", json={"tags": ["club"], "group_ids": [g]}))
    assert inv == {"added": 5, "already_invited": 0, "total": 5}
    assert ok(owner.post(f"/api/events/{eid}/invitees", json={"tags": ["club"]}))["added"] == 0

    # Entwurf: noch kein Versand, keine öffentliche Seite
    assert "event_not_published" in codes(ok(owner.get(f"/api/events/{eid}/send-check"))["blockers"])
    ok(owner.post(f"/api/events/{eid}/publish"))
    chk = ok(owner.get(f"/api/events/{eid}/send-check"))
    assert chk["blockers"] == [] and chk["recipient_count"] == 3
    assert chk["skipped"] == {"suppressed": 1, "not_test_recipient": 1} and chk["sending_mode"] == "internal_only"

    err(owner.post(f"/api/events/{eid}/send-invitations", headers=idem(), json={"confirm": {"recipient_count": 5}}), 409, "confirm_mismatch")
    key = idem()
    s = ok(owner.post(f"/api/events/{eid}/send-invitations", headers=key, json={"confirm": {"recipient_count": 3}}), 202)
    assert s["recipient_count"] == 3 and s["replay"] is False
    assert ok(owner.post(f"/api/events/{eid}/send-invitations", headers=key, json={"confirm": {"recipient_count": 3}}), 202)["replay"]

    # Worker: Einladungen als Einzelnachrichten mit ICS
    box = wk.run()
    invites = [x for x in box.for_org(org) if x["payload"]["subject"].startswith("Einladung")]
    assert sorted(x["to"][0] for x in invites) == ["ev-a@example.org", "ev-b@example.org", "ev-c@example.org"], \
        su.execute("SELECT kind, status, last_error FROM ccm.event_mailings WHERE event_id = %s", (eid,)).fetchall()
    tok = {}
    for x in invites:
        p = x["payload"]
        att = p["attachments"][0]
        assert att["content_type"] == "text/calendar" and base64.b64decode(att["content"]).startswith(b"BEGIN:VCALENDAR\r\n")
        tok[x["to"][0]] = path_of(link(p["text"], rf"https://\S+/e/{org}/[A-Za-z0-9_-]{{32}}"))
    assert box.to(org, "ev-s@example.org") == [] and box.to(org, "ev-x@example.org") == []

    # Stundenlimit der Person (1): die drei Einladungen zählen nicht – eine eigene Nachricht geht noch, die zweite nicht
    def own_message(subject, cid):
        d = ok(owner.post("/api/messages", json={"mode": "individual"}), 201)
        d = ok(owner.patch(f"/api/messages/{d['message_id']}", json={
            "version": d["version"], "classification": "regular", "declaration_regular": True, "subject": subject,
            "body_html": "<p>Info</p>", "recipients": {"contact_ids": [cid]}}))
        return owner.post(f"/api/messages/{d['message_id']}/send", headers=idem(),
                          json={"confirm": {"version": d["version"], "recipient_count": 1, "classification": "regular"}})
    ok(own_message("Anfahrt", k["ev-a@example.org"]), 202)
    r = err(own_message("Noch eine", k["ev-b@example.org"]), 429, "limit_reached")
    assert r["details"]["limit"] == "user_rate"
    # Betreiber hebt das Limit wieder an: bei ausgeschöpftem Personenlimit würden Erinnerung/Absage sonst liegen bleiben
    # (Fehler, siehe test_e2e_system_mails_ignore_exhausted_user_limit und docs/patches/e2e-system-mail-user-limit.patch)
    ok(_op(su, org, "limits", limits={"per_user_hourly_sends": 50}))

    # Rückmeldung über /e: GET ändert nichts, POST speichert; Kapazität 3 -> vierte Zusage auf die Warteliste
    a_path = tok["ev-a@example.org"]
    assert pub.get(a_path + "?r=accepted").status_code == 200
    assert ok(owner.get(f"/api/events/{eid}/stats"))["by_status"]["accepted"] == 0
    assert pub.post(a_path, data={"status": "accepted", "plus_ones": "0"}).status_code == 200
    assert pub.post(tok["ev-b@example.org"], data={"status": "accepted"}).status_code == 200
    # Außenstehender (weitergeleiteter Link) sagt zu – Mails an ihn bleiben im Testmodus trotzdem aus
    x_row = su.execute("SELECT invitee_id, token_gen FROM ccm.event_invitees WHERE event_id = %s AND email_norm = 'ev-x@example.org'",
                       (eid,)).fetchone()
    x_path = f"/e/{org}/{w_events.rsvp_token(org, x_row['invitee_id'], x_row['token_gen'])}"
    assert pub.post(x_path, data={"status": "accepted"}).status_code == 200
    r = pub.post(tok["ev-c@example.org"], data={"status": "accepted", "lang": "en"})
    assert r.status_code == 200 and "waiting list" in r.text
    assert pub.post(a_path, data={"status": "maybe"}).status_code == 422
    stats = ok(owner.get(f"/api/events/{eid}/stats"))
    assert stats["by_status"]["accepted"] == 3 and stats["by_status"]["waitlist"] == 1 and stats["seats_taken"] == 3
    board = ok(owner.get(f"/api/events/{eid}/invitees?status=waitlist"))
    assert [i["email"] for i in board["items"]] == ["ev-c@example.org"]

    # Erinnerungen (24 h vorher): Antwortzeit per Zeitstempel vor den Erinnerungszeitpunkt legen; idempotent
    su.execute("UPDATE ccm.event_invitees SET responded_at = now() - interval '2 hours' WHERE event_id = %s AND status = 'accepted'", (eid,))
    n0 = len(box.for_org(org))
    wk.run()
    wk.run()
    rem = [x for x in box.for_org(org)[n0:] if x["payload"]["subject"].startswith("Erinnerung")]
    assert sorted(x["to"][0] for x in rem) == ["ev-a@example.org", "ev-b@example.org"]
    rm = su.execute("SELECT status, last_error FROM ccm.event_mailings WHERE event_id = %s AND kind = 'reminder' ORDER BY status",
                    (eid,)).fetchall()
    assert len(rm) == 3 and [x["status"] for x in rm].count("queued") == 2
    assert next(x for x in rm if x["status"] != "queued")["last_error"] == "not_test_recipient"

    # Absage mit Benachrichtigung (nur Zusagen/Vielleicht); Wiederholung ändert nichts
    c = ok(owner.post(f"/api/events/{eid}/cancel", json={"notify": True, "reason": "Unwetterwarnung"}))
    assert c["status"] == "cancelled" and c["result"]["notified"] == 2           # ev-x: kein Testempfänger -> keine Absage-Mail
    assert ok(owner.post(f"/api/events/{eid}/cancel", json={"notify": True}))["result"]["replay"] is True
    n1 = len(box.for_org(org))
    wk.run()
    can = box.for_org(org)[n1:]
    assert sorted(x["to"][0] for x in can) == ["ev-a@example.org", "ev-b@example.org"]
    assert all("Unwetterwarnung" in x["payload"]["html"] for x in can)
    r = pub.post(a_path, data={"status": "declined"})
    assert r.status_code == 409
    err(owner.patch(f"/api/events/{eid}", json={"title": "Neu"}), 409, "invalid_state")

    box.assert_only_test_recipients(o)
    box.assert_no_duplicates()
    items = audit_actions(owner)
    acts = [i["action"] for i in items]
    assert acts.count("event.rsvp") == 4 and "event.cancelled" in acts and "event.published" in acts
    assert_audit_clean(items)


@pytest.mark.xfail(strict=True, reason="Fehler: Systemmails (Veranstaltung/Automation) bleiben am ausgeschöpften Stundenlimit der "
                                       "Person hängen; Fix in docs/patches/e2e-system-mail-user-limit.patch (danach Marker entfernen)")
def test_e2e_system_mails_ignore_exhausted_user_limit(su, api, wk):
    """Migration 129: Systemmails zählen nicht gegen per_user_hourly_sends – sie dürfen dann auch nicht daran scheitern."""
    o = new_org(su, "lim", test_recipients=["lim-a@example.org", "lim-b@example.org"])
    org = o["org"]
    owner = api(o)
    wk.watch(o)
    ok(_op(su, org, "limits", limits={"per_user_hourly_sends": 1}))
    a = new_contact(owner, "lim-a@example.org", first_name="A", locale="de")["contact_id"]
    b = new_contact(owner, "lim-b@example.org", first_name="B", locale="de")["contact_id"]
    g = ok(owner.post("/api/contact-groups", json={"name": "Neu"}), 201)["group_id"]
    au = ok(owner.post("/api/automations", json={"name": "Willkommen", "trigger_type": "contact_added_to_group", "classification": "regular",
                                                 "trigger_config": {"group_id": g},
                                                 "steps": [{"type": "send_email", "subject": "Willkommen", "body_html": "<p>Hallo</p>"}]}), 201)
    ok(owner.post(f"/api/automations/{au['automation_id']}/activate"))
    start = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    ev = ok(owner.post("/api/events", json={"title": "Treffen", "starts_at": start.isoformat(),
                                            "ends_at": (start + timedelta(hours=1)).isoformat()}), 201)
    ok(owner.post(f"/api/events/{ev['event_id']}/invitees", json={"contact_ids": [a]}))
    ok(owner.post(f"/api/events/{ev['event_id']}/publish"))
    # eigene Nachricht schöpft das Limit (1) aus
    d = ok(owner.post("/api/messages", json={"mode": "individual"}), 201)
    d = ok(owner.patch(f"/api/messages/{d['message_id']}", json={
        "version": d["version"], "classification": "regular", "declaration_regular": True, "subject": "Vorab",
        "body_html": "<p>x</p>", "recipients": {"contact_ids": [a]}}))
    ok(owner.post(f"/api/messages/{d['message_id']}/send", headers=idem(),
                  json={"confirm": {"version": d["version"], "recipient_count": 1, "classification": "regular"}}), 202)
    ok(owner.post(f"/api/events/{ev['event_id']}/send-invitations", headers=idem(), json={"confirm": {"recipient_count": 1}}), 202)
    ok(owner.post(f"/api/contact-groups/{g}/members", json={"contact_ids": [b]}))
    box = wk.run()
    subjects = sorted(x["payload"]["subject"] for x in box.for_org(org))
    assert subjects == ["Einladung: Treffen", "Vorab", "Willkommen"], (
        subjects, su.execute("SELECT status, last_error FROM ccm.event_mailings WHERE event_id = %s", (ev["event_id"],)).fetchall())


# =====================================================================================================
# 6  Automationen: Anmeldeformular -> DOI -> Willkommen; Geburtstag; Pause; Rekursionsschutz
# =====================================================================================================
def test_e2e_automation(su, api, wk):
    from ccm.r_automation import form_token
    tests = ["fan@example.org", "late@example.org", "after@example.org", "bday@example.org", "loop@example.org"]
    o = new_org(su, "auto", test_recipients=tests)
    org = o["org"]
    owner = api(o)
    wk.watch(o)
    pub = public_client()
    ok(owner.patch("/api/org/settings", json={"timezone": "Europe/Berlin"}))
    welcome_group = ok(owner.post("/api/contact-groups", json={"name": "Newsletter-Anmeldungen"}), 201)["group_id"]
    form = ok(owner.post("/api/forms", json={
        "name": "Newsletter", "text_version": "nl-2026-12", "default_locale": "de", "group_ids": [welcome_group],
        "relationship": "supporter",
        "consent_text": {"de": "Ich möchte den Newsletter per E-Mail erhalten.", "en": "I agree to receive the newsletter."},
        "fields": {"first_name": "required", "last_name": "off", "locale": "optional"}}), 201)
    send = {"type": "send_email", "subject": "Willkommen {{first_name}}", "body_html": "<p>Schön, dass du da bist, {{first_name}}!</p>"}
    welcome = ok(owner.post("/api/automations", json={"name": "Willkommen", "trigger_type": "contact_added_to_group",
                                                      "trigger_config": {"group_id": welcome_group}, "classification": "regular",
                                                      "steps": [send]}), 201)
    wid = welcome["automation_id"]
    assert ok(owner.post(f"/api/automations/{wid}/activate"))["status"] == "active"

    # Öffentliches Formular (Mindest-Ausfüllzeit: Zeitstempel 30 s alt)
    fpath = f"/f/{org}/{form['form_id']}"
    page = pub.get(fpath)
    assert page.status_code == 200 and 'name="website"' in page.text and "<script" not in page.text
    ts = form_token(org, form["form_id"], int(time.time()) - 30)
    r = pub.post(fpath, data={"email": "fan@example.org", "first_name": "Fan", "consent": "1", "ts": ts, "website": ""})
    assert r.status_code == 200
    r = pub.post(fpath, data={"email": "fremd@example.org", "first_name": "Fremd", "consent": "1", "ts": ts})
    assert r.status_code == 200                                   # gleiche Antwort, aber keine Bestätigungsmail im Testmodus
    fan = ok(owner.get("/api/contacts?q=fan@example.org"))["items"][0]
    assert fan["marketing_consent"]["status"] == "pending"
    box = wk.run()
    assert box.to(org, "fremd@example.org") == []
    doi = box.to(org, "fan@example.org")
    assert len(doi) == 1 and doi[0]["idem"].startswith("ccm-sys-")
    assert ok(owner.get(f"/api/automations/{wid}/stats"))["enrolled"] == 0          # vor der Bestätigung nichts
    c_path = path_of(link(doi[0]["payload"]["text"], r"https://\S+/c/[a-z0-9-]+/[A-Za-z0-9_-]+"))
    assert pub.post(c_path, data={"lang": "de"}).status_code == 200
    wk.run()
    wel = [x for x in box.to(org, "fan@example.org") if x["payload"]["subject"].startswith("Willkommen")]
    assert len(wel) == 1 and wel[0]["payload"]["subject"] == "Willkommen Fan", (
        su.execute("SELECT status, paused_reason, checkpoint, activated_at FROM ccm.automations WHERE automation_id = %s", (wid,)).fetchall(),
        su.execute("SELECT status, step_index, last_reason, history FROM ccm.automation_runs WHERE automation_id = %s", (wid,)).fetchall(),
        su.execute("SELECT status, group_ids FROM ccm.form_signups WHERE org_id = %s", (org,)).fetchall(),
        su.execute("SELECT group_id, added_at FROM ccm.contact_group_members WHERE org_id = %s", (org,)).fetchall())
    # erneutes Absenden und weitere Runden: kein zweites Willkommen, keine zweite Bestätigungsmail
    pub.post(fpath, data={"email": "fan@example.org", "first_name": "Fan", "consent": "1", "ts": ts})
    wk.run()
    assert len(box.to(org, "fan@example.org")) == 2
    st = ok(owner.get(f"/api/automations/{wid}/stats"))
    assert st["enrolled"] == 1 and st["completed"] == 1 and st["emails_queued"] == 1
    assert ok(owner.get(f"/api/forms/{form['form_id']}"))["stats_30_days"]["confirmed"] == 1

    # Pause: Ereignisse während der Pause werden nach dem Reaktivieren nicht nachgeholt
    assert ok(owner.post(f"/api/automations/{wid}/pause"))["status"] == "paused"
    late = new_contact(owner, "late@example.org", first_name="Late")["contact_id"]
    ok(owner.post(f"/api/contact-groups/{welcome_group}/members", json={"contact_ids": [late]}))
    wk.run()
    su.execute("UPDATE ccm.contact_group_members SET added_at = now() - interval '1 minute' WHERE contact_id = %s", (late,))
    assert ok(owner.post(f"/api/automations/{wid}/activate"))["status"] == "active"
    wk.run()
    assert box.to(org, "late@example.org") == []
    after = new_contact(owner, "after@example.org", first_name="After")["contact_id"]
    ok(owner.post(f"/api/contact-groups/{welcome_group}/members", json={"contact_ids": [after]}))
    wk.run()
    assert [x["payload"]["subject"] for x in box.to(org, "after@example.org")] == ["Willkommen After"]
    runs = ok(owner.get(f"/api/automations/{wid}/runs"))["items"]
    assert sorted(x["email"] for x in runs) == ["after@example.org", "fan@example.org"]

    # Geburtstag: einmal je Jahr (Ortsdatum der Organisation), auch bei erneuter Erkennung
    bd = ok(owner.post("/api/automations", json={"name": "Geburtstag", "trigger_type": "birthday", "trigger_config": {"send_hour": 0},
                                                 "classification": "regular",
                                                 "steps": [{"type": "send_email", "subject": "Alles Gute, {{first_name}}!",
                                                            "body_html": "<p>Herzlichen Glückwunsch</p>"}]}), 201)
    bdc = new_contact(owner, "bday@example.org", first_name="Bao")["contact_id"]
    today = su.execute("SELECT (now() AT TIME ZONE 'Europe/Berlin')::date AS d").fetchone()["d"]
    born = today.replace(year=today.year - 32) if not (today.month == 2 and today.day == 29) else date(today.year - 32, 2, 29)
    ok(owner.patch(f"/api/contacts/{bdc}/custom", json={"birthday": born.isoformat()}))
    ok(owner.post(f"/api/automations/{bd['automation_id']}/activate"))
    wk.run()
    su.execute("UPDATE ccm.automations SET checkpoint = NULL WHERE automation_id = %s", (bd["automation_id"],))   # erzwungen erneut
    wk.run()
    assert [x["payload"]["subject"] for x in box.to(org, "bday@example.org")] == ["Alles Gute, Bao!"]
    bruns = ok(owner.get(f"/api/automations/{bd['automation_id']}/runs"))["items"]
    assert [x["instance_key"] for x in bruns] == [f"birthday:{today.year}"]

    # Rekursionsschutz: A (Gruppe 1 -> Gruppe 2) und B (Gruppe 2 -> Gruppe 1 neu) laufen je Kontakt nur einmal
    g1 = ok(owner.post("/api/contact-groups", json={"name": "Pingpong 1"}), 201)["group_id"]
    g2 = ok(owner.post("/api/contact-groups", json={"name": "Pingpong 2"}), 201)["group_id"]
    a1 = ok(owner.post("/api/automations", json={"name": "A", "trigger_type": "contact_added_to_group", "classification": "regular",
                                                 "trigger_config": {"group_id": g1},
                                                 "steps": [{**send, "subject": "A"}, {"type": "add_to_group", "group_id": g2}]}), 201)
    a2 = ok(owner.post("/api/automations", json={"name": "B", "trigger_type": "contact_added_to_group", "classification": "regular",
                                                 "trigger_config": {"group_id": g2},
                                                 "steps": [{**send, "subject": "B"}, {"type": "remove_from_group", "group_id": g1},
                                                           {"type": "add_to_group", "group_id": g1}]}), 201)
    for a in (a1, a2):
        ok(owner.post(f"/api/automations/{a['automation_id']}/activate"))
    lp = new_contact(owner, "loop@example.org", first_name="Loop")["contact_id"]
    ok(owner.post(f"/api/contact-groups/{g1}/members", json={"contact_ids": [lp]}))
    wk.run(6)
    assert sorted(x["payload"]["subject"] for x in box.to(org, "loop@example.org")) == ["A", "B"]
    for a in (a1, a2):
        assert ok(owner.get(f"/api/automations/{a['automation_id']}/stats"))["enrolled"] == 1

    box.assert_only_test_recipients(o)
    box.assert_no_duplicates()
    items = audit_actions(owner)
    acts = [i["action"] for i in items]
    assert acts.count("automation.activate") == 5 and "automation.pause" in acts
    assert_audit_clean(items)


# =====================================================================================================
# 7  Mandantentrennung (Stichproben über die Objekte der Abläufe)
# =====================================================================================================
def test_e2e_cross_tenant(su, api, wk):
    from ccm import unsub, w_events
    a = new_org(su, "ta", test_recipients=["iso@example.org"])
    b = new_org(su, "tb", test_recipients=["iso@example.org"])
    ca, cb = api(a), api(b)
    A, B = a["org"], b["org"]
    wk.watch(a, b)
    ok(_op(su, A, "marketing", enabled=True, approved_by="E2E", confirm=f"MARKETING {A}"))
    k = new_contact(ca, "iso@example.org", first_name="Iso", tags=["club"])["contact_id"]
    g = ok(ca.post("/api/contact-groups", json={"name": "A-Gruppe"}), 201)["group_id"]
    imp = ok(ca.post("/api/contacts/imports", files={"file": ("a.csv", b"email\nimp@example.org\n", "text/csv")}), 201)
    seg = ok(ca.post("/api/segments", json={"name": "A", "definition": {"op": "all", "rules": [
        {"field": "tags", "operator": "has_any", "value": ["club"]}]}}), 201)
    camp = ok(ca.post("/api/campaigns", json={"name": "A", "subject": "S", "body_html": "<p>x</p>", "audience": {"tags": ["club"]}}), 201)
    start = (datetime.now(timezone.utc) + timedelta(days=5)).replace(microsecond=0)
    ev = ok(ca.post("/api/events", json={"title": "A-Fest", "starts_at": start.isoformat(),
                                         "ends_at": (start + timedelta(hours=1)).isoformat()}), 201)
    ok(ca.post(f"/api/events/{ev['event_id']}/invitees", json={"contact_ids": [k]}))
    ok(ca.post(f"/api/events/{ev['event_id']}/publish"))
    auto = ok(ca.post("/api/automations", json={"name": "A", "trigger_type": "manual", "classification": "regular",
                                                "steps": [{"type": "send_email", "subject": "S", "body_html": "<p>x</p>"}]}), 201)
    form = ok(ca.post("/api/forms", json={"name": "A", "text_version": "v1", "consent_text": {"en": "I agree to receive emails."}}), 201)
    msg = ok(ca.post("/api/messages", json={"mode": "individual"}), 201)
    msg = ok(ca.patch(f"/api/messages/{msg['message_id']}", json={"version": msg["version"], "classification": "regular",
                                                                   "declaration_regular": True, "subject": "Hallo", "body_html": "<p>x</p>",
                                                                   "recipients": {"contact_ids": [k]}}))
    att = ok(ca.post("/api/attachments", files={"file": ("a.txt", b"hallo", "text/plain")}), 201)
    ok(ca.post(f"/api/messages/{msg['message_id']}/send", headers=idem(),
               json={"confirm": {"version": msg["version"], "recipient_count": 1, "classification": "regular"}}), 202)
    box = wk.run()
    sent = box.to(A, "iso@example.org")
    assert len(sent) == 1

    # B sieht keines der Objekte von A (404) und keine Listeneinträge
    for path in (f"/api/contacts/{k}", f"/api/contacts/{k}/consents", f"/api/contacts/{k}/activity", f"/api/contacts/{k}/custom",
                 f"/api/contact-groups/{g}", f"/api/contacts/imports/{imp['import_id']}", f"/api/segments/{seg['segment_id']}",
                 f"/api/campaigns/{camp['campaign_id']}", f"/api/campaigns/{camp['campaign_id']}/stats",
                 f"/api/events/{ev['event_id']}", f"/api/events/{ev['event_id']}/invitees",
                 f"/api/automations/{auto['automation_id']}", f"/api/forms/{form['form_id']}",
                 f"/api/messages/{msg['message_id']}", f"/api/messages/{msg['message_id']}/recipients",
                 f"/api/attachments/{att['attachment_id']}"):
        assert cb.get(path).status_code == 404, path
    for path, body in ((f"/api/contacts/imports/{imp['import_id']}/commit", {"mapping": {"email": "email"}, "relationship": "member",
                                                                            "source_note": "fremd"}),
                       (f"/api/contact-groups/{g}/members", {"contact_ids": [k]}),
                       (f"/api/campaigns/{camp['campaign_id']}/check", {}),
                       (f"/api/events/{ev['event_id']}/publish", {}),
                       (f"/api/automations/{auto['automation_id']}/activate", {}),
                       (f"/api/messages/{msg['message_id']}/cancel", {})):
        assert cb.post(path, json=body).status_code == 404, path
    # eigene Objekte von B dürfen keine fremden IDs aufnehmen
    gb = ok(cb.post("/api/contact-groups", json={"name": "B-Gruppe"}), 201)["group_id"]
    assert ok(cb.post(f"/api/contact-groups/{gb}/members", json={"contact_ids": [k]}))["not_found"] == 1
    r = cb.post("/api/campaigns", json={"name": "B", "audience": {"segment_ids": [seg["segment_id"]]}})
    assert r.status_code == 422 and r.json()["details"]["fields"]["audience"] == "segment_not_found"
    assert ok(cb.get("/api/contacts"))["total"] == 0 and ok(cb.get("/api/campaigns"))["items"] == []
    assert ok(cb.get("/api/events"))["items"] == [] and ok(cb.get("/api/automations"))["items"] == []
    assert ok(cb.get("/api/segments"))["items"] == [] and ok(cb.get("/api/forms"))["items"] == []
    assert csv_rows(cb.get("/api/contacts/export/csv").content) == []
    assert all("iso@" not in str(i) for i in ok(cb.get("/api/org/audit"))["items"])

    # Öffentliche Links von A mit der Organisation B in der URL: 404
    pub = public_client()
    inv = su.execute("SELECT invitee_id, token_gen FROM ccm.event_invitees WHERE event_id = %s", (ev["event_id"],)).fetchone()
    etok = w_events.rsvp_token(A, inv["invitee_id"], inv["token_gen"])
    assert pub.get(f"/e/{A}/{etok}").status_code == 200 and pub.get(f"/e/{B}/{etok}").status_code == 404
    upath = path_of(unsub.url(A, "iso@example.org", "marketing"))
    assert pub.get(upath).status_code == 200 and pub.get(upath.replace(f"/u/{A}/", f"/u/{B}/")).status_code == 404
    assert pub.get(f"/f/{B}/{form['form_id']}").status_code == 404
    # Zustellmeldung zur Mail von A ändert nichts bei B
    ok(webhook(pub, "email.bounced", sent[0]["id"], ["iso@example.org"], bounce={"type": "Permanent"}))
    assert ok(cb.get("/api/suppressions"))["total"] == 0 and ok(ca.get("/api/suppressions"))["total"] == 1
    assert box.for_org(B) == []
