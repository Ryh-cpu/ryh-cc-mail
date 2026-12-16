"""Strang KI: standardmäßig aus, Betreiberschalter, Bestätigung der Auftragsverarbeitung, Freigabe für Mail-Inhalte,
Schwärzung mit Wiederherstellung, Kontingent/Ratenlimit, bereinigte Ausgaben, Protokoll ohne Inhalte, Mandantentrennung, Rechte.
Der Anbieter (Anthropic Messages API) wird ausschließlich gemockt (httpx.MockTransport) – keine echten Aufrufe."""
from __future__ import annotations

import json
import uuid

import httpx
import pytest

from ccm import ai as A

from .conftest import make_org


# ------------------------------------------------------------------ Hilfen
@pytest.fixture(autouse=True)
def _env(monkeypatch, su):
    monkeypatch.setenv("CCM_AI_ENABLED", "1")
    monkeypatch.setenv("CCM_AI_ANTHROPIC_KEY", "sk-test-not-real")
    monkeypatch.setenv("CCM_AI_DEFAULT_PROVIDER", "anthropic")      # diese Datei prüft den Anthropic-Weg; OpenAI: test_ai_openai.py
    monkeypatch.delenv("CCM_AI_PROVIDER", raising=False)
    monkeypatch.delenv("CCM_AI_MODEL", raising=False)
    monkeypatch.delenv("CCM_AI_DEFAULT_MONTHLY_TOKENS", raising=False)
    monkeypatch.delenv("CCM_AI_RATE_PER_MIN", raising=False)
    # Tarif-Funktion kommt aus dem Betreiber-Strang (090). Fehlt sie in der Testdatenbank, Platzhalter mit true anlegen.
    su.execute("""DO $$BEGIN
                    IF to_regprocedure('ccm.org_feature(text,text)') IS NULL THEN
                      CREATE FUNCTION ccm.org_feature(_org text, _feature text) RETURNS boolean LANGUAGE sql STABLE
                        AS 'SELECT true';
                    END IF; END$$""")
    # Mit der echten Tarif-Funktion (090) ist ai standardmäßig aus: für die Tests in allen Tarifen freischalten.
    su.execute("""UPDATE ccm.plans SET features = coalesce(features, '{}'::jsonb) || '{"ai": true}'::jsonb""")


@pytest.fixture()
def claude(monkeypatch):
    """Gemockte Messages API. state['reply'](body) -> dict|str, state['status'], state['raise']."""
    state: dict = {"calls": [], "status": 200, "raise": None, "tokens": (120, 80),
                   "reply": lambda body: {"subject": "Hallo", "body_html": "<p>Vorschlag</p>"}}

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        state["calls"].append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        if state["raise"]:
            raise state["raise"](request)
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"type": "error", "error": {"type": "x", "message": "secret detail"}})
        obj = state["reply"](body)
        return httpx.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "text", "text": obj if isinstance(obj, str) else json.dumps(obj)}],
            "stop_reason": "end_turn", "usage": {"input_tokens": state["tokens"][0], "output_tokens": state["tokens"][1]}})
    monkeypatch.setattr(A, "TRANSPORT", httpx.MockTransport(handler))
    return state


def new_org(su) -> dict:
    return make_org(su, f"ai-{uuid.uuid4().hex[:10]}")


def enable(c, features=A.FEATURES, **kw):
    r = c.put("/api/ai/settings", json={"enabled": True, "allowed_features": list(features),
                                        "confirm_data_processing": {"accepted": True, "version": A.DPA_VERSION}, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def conversation(su, o, body="Hi, please call me at +49 170 1234567 or write to lan.nguyen@ext.test. Thanks, Lan"):
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (o["org"],))
    cid = su.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, participants, last_from, snippet, message_count)
                        VALUES (%s,'Termin','termin',%s,'Lan','snippet',1) RETURNING conversation_id""",
                     (o["org"], ["lan.nguyen@ext.test"])).fetchone()["conversation_id"]
    iid = su.execute("""INSERT INTO ccm.inbound_messages(org_id, conversation_id, provider_email_id, fetch_status, from_email, from_name,
                                                         subject, body_html, body_text, received_at)
                        VALUES (%s,%s,%s,'fetched','lan.nguyen@ext.test','Lan','Termin','<p>x</p>',%s,now()) RETURNING inbound_id""",
                     (o["org"], cid, uuid.uuid4().hex, body)).fetchone()["inbound_id"]
    return str(cid), str(iid)


def audits(su, org: str, action: str = "ai.call") -> list[dict]:
    return su.execute("SELECT details, target_id FROM ccm.audit WHERE org_id = %s AND action = %s ORDER BY id", (org, action)).fetchall()


# ------------------------------------------------------------------ Schalter und Standard
def test_global_switch_off_hides_everything(su, api, claude, monkeypatch):
    o = new_org(su)
    c = api(o)
    monkeypatch.setenv("CCM_AI_ENABLED", "0")
    assert c.get("/api/ai/features").status_code == 404
    assert c.get("/api/ai/settings").status_code == 404
    assert c.put("/api/ai/settings", json={"enabled": True}).status_code == 404
    assert c.post("/api/ai/compose", json={"instructions": "x"}).status_code == 404
    monkeypatch.delenv("CCM_AI_ENABLED")                     # nicht gesetzt = aus
    assert c.post("/api/ai/compose", json={"instructions": "x"}).status_code == 404
    assert claude["calls"] == []


def test_off_by_default(su, api, claude):
    o = new_org(su)
    c = api(o)
    f = c.get("/api/ai/features").json()
    assert f["enabled"] is False and f["reason"] == "ai_disabled"
    assert all(not v["enabled"] for v in f["features"].values())
    s = c.get("/api/ai/settings").json()
    assert s["enabled"] is False and s["redact_pii"] is True and s["allow_mail_content"] is False and s["retention"] == "none"
    r = c.post("/api/ai/compose", json={"instructions": "Einladung zum Treffen"})
    assert r.status_code == 403 and r.json()["error"] == "ai_disabled"
    assert claude["calls"] == []


def test_enable_requires_confirmation(su, api, claude):
    o = new_org(su)
    c = api(o)
    r = c.put("/api/ai/settings", json={"enabled": True, "allowed_features": ["compose"]})
    assert r.status_code == 409 and r.json()["error"] == "ai_confirmation_required"
    assert r.json()["details"]["dpa_version"] == A.DPA_VERSION
    r = c.put("/api/ai/settings", json={"enabled": True, "confirm_data_processing": {"accepted": True, "version": "old-1"}})
    assert r.status_code == 409 and r.json()["error"] == "ai_dpa_version_mismatch"
    r = c.put("/api/ai/settings", json={"enabled": True, "confirm_data_processing": {"accepted": False, "version": A.DPA_VERSION}})
    assert r.status_code == 422
    assert c.put("/api/ai/settings", json={"allowed_features": ["nope"]}).status_code == 422
    s = enable(c, ["compose"])
    assert s["enabled"] and s["dpa_confirmed"] and s["dpa_version"] == A.DPA_VERSION
    assert s["data_processing_confirmed_by"] == str(o["user"])
    # Ältere Fassung bestätigt → gilt nicht mehr als bestätigt, Nutzung gesperrt
    su.execute("UPDATE ccm.ai_settings SET dpa_version = 'old-1' WHERE org_id = %s", (o["org"],))
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 403 and r.json()["error"] == "ai_confirmation_required"
    # Datenbank lässt Einschalten ohne Bestätigung nicht zu
    import psycopg
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE ccm.ai_settings SET data_processing_confirmed_by = NULL WHERE org_id = %s", (o["org"],))
    a = audits(su, o["org"], "ai.settings_changed")
    assert a and a[-1]["details"]["enabled"] is True and a[-1]["details"]["dpa_confirmed"] is True
    assert claude["calls"] == []


def test_feature_not_allowed_and_provider_missing(su, api, claude, monkeypatch):
    o = new_org(su)
    c = api(o)
    enable(c, ["compose"])
    r = c.post("/api/ai/improve", json={"text": "hallo"})
    assert r.status_code == 403 and r.json()["error"] == "ai_feature_not_allowed"
    f = c.get("/api/ai/features").json()
    assert f["features"]["compose"]["enabled"] and f["features"]["improve"]["reason"] == "ai_feature_not_allowed"
    monkeypatch.delenv("CCM_AI_ANTHROPIC_KEY")
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 503 and r.json()["error"] == "ai_provider_unavailable"
    assert claude["calls"] == []


# ------------------------------------------------------------------ Kernablauf
def test_compose_request_shape_sanitised_metered_audited(su, api, claude):
    o = new_org(su)
    c = api(o)
    enable(c)
    claude["reply"] = lambda body: {"subject": "Einladung\r\nBcc: x@y.test", "body_html":
                                    '<p onclick="steal()">Liebe Mitglieder,</p><script>alert(1)</script>'
                                    '<a href="javascript:alert(1)">klick</a><img src="https://t.example/p.gif">'}
    r = c.post("/api/ai/compose", json={"instructions": "Einladung Sommerfest am Samstag", "tone": "friendly", "locale": "de"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["suggestion_only"] is True and j["review_required"] is True and j["mail_content_used"] is False
    h = j["suggestion"]["body_html"]
    assert "<script" not in h and "onclick" not in h and "javascript:" not in h and "<img" not in h
    assert "Liebe Mitglieder" in h and "\n" not in j["suggestion"]["subject"] and "\r" not in j["suggestion"]["subject"]
    assert j["usage"] == {"tokens_in": 120, "tokens_out": 80}
    call = claude["calls"][0]
    assert call["url"] == "https://api.anthropic.com/v1/messages"
    assert call["headers"]["x-api-key"] == "sk-test-not-real" and call["headers"]["anthropic-version"] == "2023-06-01"
    assert call["body"]["model"] == "claude-sonnet-5-5" and call["body"]["max_tokens"] == A.MAX_TOKENS["compose"]
    assert "German" in call["body"]["system"] and "Sommerfest" in call["body"]["messages"][0]["content"]
    assert "metadata" not in call["body"]                       # keine Benutzerkennungen an den Anbieter
    u = su.execute("SELECT * FROM ccm.ai_usage WHERE org_id = %s", (o["org"],)).fetchall()
    assert len(u) == 1 and u[0]["feature"] == "compose" and u[0]["tokens_in"] == 120 and u[0]["tokens_out"] == 80
    a = audits(su, o["org"])
    assert len(a) == 1
    d = a[0]["details"]
    assert set(d) == {"feature", "outcome", "tokens_in", "tokens_out", "model", "redactions", "mail_content"}
    assert d["outcome"] == "ok" and d["tokens_in"] == 120
    dumped = json.dumps(a)
    assert "Sommerfest" not in dumped and "Mitglieder" not in dumped
    usage = c.get("/api/ai/usage").json()
    assert usage["used_tokens"] == 200 and usage["by_feature"][0]["feature"] == "compose"
    # Modellwahl der Organisation
    c.put("/api/ai/settings", json={"model": "claude-haiku-5-5"})
    c.post("/api/ai/compose", json={"instructions": "kurz"})
    assert claude["calls"][-1]["body"]["model"] == "claude-haiku-5-5"
    assert c.put("/api/ai/settings", json={"model": "gpt-x"}).status_code == 422


def test_all_features_shapes(su, api, claude):
    o = new_org(su)
    c = api(o)
    enable(c, allow_mail_content=True)
    cid, iid = conversation(su, o)
    replies = {
        "improve": {"body_html": "<p>Besser</p>", "changes": ["Grammatik", "<b>Ton</b>"]},
        "translate": {"subject": "Hello", "body_html": "<p>Hello</p>"},
        "subject_suggestions": {"subjects": ["A", "B", "C", "D", "E", "F", "G"]},
        "newsletter_draft": {"subject": "News", "preheader": "Kurz", "blocks": [
            {"type": "heading", "html": "<h2>Titel</h2>"}, {"type": "evil", "html": "<p>x</p>"},
            {"type": "text", "html": "<p>Text</p><script>x</script>"}]},
        "summarise": {"summary": "Lan bittet um Rückruf.", "key_points": ["Rückruf"], "open_questions": [], "action_items": ["anrufen"]},
        "reply": {"body_html": "<p>Gern!</p>"},
    }
    task = {}
    claude["reply"] = lambda body: replies[task["f"]]
    for f, path, body in [("improve", "improve", {"text": "<p>hallo welt</p>"}),
                          ("translate", "translate", {"text": "Hallo", "target_locale": "en"}),
                          ("subject_suggestions", "subject-suggestions", {"text": "Sommerfest"}),
                          ("newsletter_draft", "newsletter-draft", {"topic": "Sommerfest", "audience": "Mitglieder"}),
                          ("summarise", "summarise", {"conversation_id": cid}),
                          ("reply", "reply", {"conversation_id": cid, "instructions": "zusagen"})]:
        task["f"] = f
        r = c.post(f"/api/ai/{path}", json=body)
        assert r.status_code == 200, (f, r.text)
        s = r.json()["suggestion"]
        if f == "improve":
            assert s["changes"] == ["Grammatik", "Ton"]
        if f == "translate":
            assert s["subject"] == "Hello" and s["target_locale"] == "en"
            assert "English" in claude["calls"][-1]["body"]["system"]
        if f == "subject_suggestions":
            assert s["subjects"] == ["A", "B", "C", "D", "E"]
        if f == "newsletter_draft":
            assert [b["type"] for b in s["blocks"]] == ["heading", "text"] and "<script" not in s["body_html"]
        if f == "summarise":
            assert s["action_items"] == ["anrufen"] and r.json()["mail_content_used"] is True
        if f == "reply":
            assert s["subject"] == "Re: Termin" and "Gern" in s["body_html"]
    # Übersetzung einer eingegangenen Mail = Mail-Inhalt
    task["f"] = "translate"
    r = c.post("/api/ai/translate", json={"inbound_id": iid, "target_locale": "vi"})
    assert r.status_code == 200 and r.json()["mail_content_used"] is True
    assert c.post("/api/ai/translate", json={"text": "x", "target_locale": "xx"}).status_code == 422
    assert c.post("/api/ai/translate", json={"text": "x"}).status_code == 422


def test_search_assist_needs_no_mail_content(su, api, claude):
    o = new_org(su)
    c = api(o)
    enable(c, ["search_assist"])                   # allow_mail_content bleibt false
    claude["reply"] = lambda body: {"target": "conversations", "params": {"folder": "inbox", "unread": True, "evil": "x"},
                                    "explanation": "Ungelesene im Posteingang"}
    r = c.post("/api/ai/search-assist", json={"query": "ungelesene Mails im Posteingang"})
    assert r.status_code == 200, r.text
    s = r.json()["suggestion"]
    assert s == {"target": "conversations", "endpoint": "/api/mailbox/conversations", "params": {"folder": "inbox", "unread": True},
                 "explanation": "Ungelesene im Posteingang"}
    claude["reply"] = lambda body: "```json\n{\"target\": \"weird\", \"params\": {\"q\": \"Rechnung Mai\", \"scope\": \"bad\"}}\n```"
    s = c.post("/api/ai/search-assist", json={"query": "Rechnung vom Mai"}).json()["suggestion"]
    assert s["target"] == "mailbox_search" and s["params"] == {"q": "Rechnung Mai"}
    assert "<data name=\"query\">" in claude["calls"][-1]["body"]["messages"][0]["content"]
    assert c.post("/api/ai/search-assist", json={"query": "x"}).status_code == 422


# ------------------------------------------------------------------ Mail-Inhalte und Schwärzung
def test_mail_content_gate(su, api, claude):
    o = new_org(su)
    c = api(o)
    enable(c)
    cid, iid = conversation(su, o)
    for path, body in [("reply", {"conversation_id": cid}), ("summarise", {"conversation_id": cid}),
                       ("reply", {"inbound_id": iid}), ("translate", {"inbound_id": iid, "target_locale": "en"})]:
        r = c.post(f"/api/ai/{path}", json=body)
        assert r.status_code == 403 and r.json()["error"] == "ai_mail_content_not_allowed", path
    f = c.get("/api/ai/features").json()["features"]
    assert f["reply"]["reason"] == "ai_mail_content_not_allowed" and f["compose"]["enabled"]
    assert claude["calls"] == []
    c.put("/api/ai/settings", json={"allow_mail_content": True})
    claude["reply"] = lambda body: {"body_html": "<p>Ich rufe Sie unter [[PHONE_1]] an oder schreibe an [[EMAIL_1]].</p>"}
    r = c.post("/api/ai/reply", json={"conversation_id": cid})
    assert r.status_code == 200, r.text
    sent = claude["calls"][0]["body"]["messages"][0]["content"]
    assert "Thanks, Lan" in sent                                   # Inhalt wurde (bewusst) übermittelt …
    assert "lan.nguyen@ext.test" not in sent and "1234567" not in sent   # … aber geschwärzt
    assert "[[EMAIL_1]]" in sent and "[[PHONE_1]]" in sent
    h = r.json()["suggestion"]["body_html"]
    assert "lan.nguyen@ext.test" in h and "+49 170 1234567" in h
    assert audits(su, o["org"])[-1]["details"]["mail_content"] is True
    assert "lan.nguyen" not in json.dumps(audits(su, o["org"]))


def test_redaction_round_trip_and_opt_out(su, api, claude):
    o = new_org(su)
    c = api(o)
    enable(c, ["improve"])
    text = "Bitte überweisen an DE89 3704 0044 0532 0130 00, Rückfragen: kasse@verein.test oder 0049 30 12345678, Mitgliedsnr 98765432."
    claude["reply"] = lambda body: {"body_html": f"<p>{body['messages'][0]['content'].split(chr(10))[-2]}</p>", "changes": []}
    r = c.post("/api/ai/improve", json={"text": text})
    assert r.status_code == 200, r.text
    sent = claude["calls"][0]["body"]["messages"][0]["content"]
    for secret in ("DE89", "kasse@verein.test", "12345678", "98765432"):
        assert secret not in sent
    assert r.json()["redactions"] == 4
    out = r.json()["suggestion"]["body_html"]
    for secret in ("DE89 3704 0044 0532 0130 00", "kasse@verein.test", "0049 30 12345678", "98765432"):
        assert secret in out
    c.put("/api/ai/settings", json={"redact_pii": False})
    r = c.post("/api/ai/improve", json={"text": text})
    assert "kasse@verein.test" in claude["calls"][1]["body"]["messages"][0]["content"] and r.json()["redactions"] == 0


def test_redactor_unit():
    red = A.Redactor()
    src = "a@b.test und a@b.test, Tel +84 912 345 678, am 2026-12-14 19:30 bzw. 14.12.2026, PLZ 10115, Konto 1234567"
    t = red.redact(src)
    assert t.count("[[EMAIL_1]]") == 2 and "[[PHONE_1]]" in t and "[[NUMBER_1]]" in t and "[[PHONE_2]]" not in t
    assert "2026-12-14 19:30" in t and "14.12.2026" in t and "10115" in t
    assert red.restore(t) == src
    assert red.restore("<b>[[EMAIL_1]]</b> [[EMAIL_9]]", escape=True) == "<b>a@b.test</b> [[EMAIL_9]]"
    assert A.Redactor(False).redact("a@b.test") == "a@b.test"
    with pytest.raises(A.AIError):
        A.parse_json("kein json")
    assert A.parse_json('Hier: {"a": 1} fertig') == {"a": 1}


# ------------------------------------------------------------------ Kontingent, Ratenlimit, Fehler, Größe
def test_quota_exceeded(su, api, claude, monkeypatch):
    o = new_org(su)
    c = api(o)
    enable(c, ["compose"])
    monkeypatch.setenv("CCM_AI_DEFAULT_MONTHLY_TOKENS", "1000")
    su.execute("""INSERT INTO ccm.ai_usage(org_id, month, feature, requests, tokens_in, tokens_out)
                  VALUES (%s, date_trunc('month', now() AT TIME ZONE 'UTC')::date, 'compose', 3, 600, 400)""", (o["org"],))
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 429 and r.json()["error"] == "ai_quota_exceeded"
    f = c.get("/api/ai/features").json()
    assert f["features"]["compose"]["reason"] == "ai_quota_exceeded" and f["quota"] == {"limit_tokens": 1000, "used_tokens": 1000}
    assert claude["calls"] == []
    monkeypatch.setenv("CCM_AI_DEFAULT_MONTHLY_TOKENS", "5000")
    assert c.post("/api/ai/compose", json={"instructions": "x"}).status_code == 200


def test_rate_limit_per_user(su, api, claude, monkeypatch):
    o = new_org(su)
    c = api(o)
    enable(c, ["compose"])
    monkeypatch.setenv("CCM_AI_RATE_PER_MIN", "2")
    assert c.post("/api/ai/compose", json={"instructions": "1"}).status_code == 200
    assert c.post("/api/ai/compose", json={"instructions": "2"}).status_code == 200
    r = c.post("/api/ai/compose", json={"instructions": "3"})
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert len(claude["calls"]) == 2


def test_provider_errors_and_limits(su, api, claude, monkeypatch):
    o = new_org(su)
    c = api(o)
    enable(c, ["compose", "improve"])
    claude["status"] = 500
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 502 and r.json() == {"error": "ai_provider_error"}
    claude["status"] = 529
    assert c.post("/api/ai/compose", json={"instructions": "x"}).json()["error"] == "ai_provider_busy"
    claude["status"], claude["raise"] = 200, lambda req: httpx.ReadTimeout("timeout", request=req)
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 504 and r.json()["error"] == "ai_timeout"
    claude["raise"] = None
    claude["reply"] = lambda body: "Das ist kein JSON"
    r = c.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 502 and r.json()["error"] == "ai_bad_output"
    outcomes = [a["details"]["outcome"] for a in audits(su, o["org"])]
    assert outcomes == ["ai_provider_error", "ai_provider_busy", "ai_timeout", "ai_bad_output"]
    assert "secret detail" not in json.dumps(audits(su, o["org"]))
    # verbrauchte Token der unbrauchbaren Antwort werden gezählt, Fehler ohne Antwort nicht
    u = su.execute("SELECT requests, tokens_in FROM ccm.ai_usage WHERE org_id = %s", (o["org"],)).fetchone()
    assert u["requests"] == 1 and u["tokens_in"] == 120
    monkeypatch.setenv("CCM_AI_MAX_INPUT_CHARS", "100")
    r = c.post("/api/ai/improve", json={"text": "x" * 101})
    assert r.status_code == 413 and r.json()["error"] == "too_large"
    assert c.post("/api/ai/compose", json={}).status_code == 422
    assert c.post("/api/ai/compose", json={"instructions": "x", "tone": "angry"}).status_code == 422


# ------------------------------------------------------------------ Mandantentrennung und Rechte
def test_tenant_isolation(su, api, claude):
    a, b = new_org(su), new_org(su)
    ca, cb = api(a), api(b)
    enable(ca, allow_mail_content=True)
    cid, iid = conversation(su, a)
    assert cb.get("/api/ai/features").json()["reason"] == "ai_disabled"        # Einstellungen je Mandant
    enable(cb, allow_mail_content=True)
    su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (b["org"],))
    for path, body in [("reply", {"conversation_id": cid}), ("summarise", {"conversation_id": cid}),
                       ("reply", {"inbound_id": iid}), ("translate", {"inbound_id": iid, "target_locale": "en"})]:
        r = cb.post(f"/api/ai/{path}", json=body)
        assert r.status_code == 404, (path, r.text)
    assert claude["calls"] == []
    claude["reply"] = lambda body: {"summary": "s", "key_points": [], "open_questions": [], "action_items": []}
    assert ca.post("/api/ai/summarise", json={"conversation_id": cid}).status_code == 200
    assert cb.get("/api/ai/usage").json()["used_tokens"] == 0
    assert ca.get("/api/ai/usage").json()["used_tokens"] == 200
    assert not audits(su, b["org"])


def test_roles(su, api, claude):
    perms = {(r["role"], r["permission"]) for r in su.execute(
        "SELECT role, permission FROM ccm.role_permissions WHERE permission LIKE 'ai.%'").fetchall()}
    assert perms == {("owner", "ai.use"), ("owner", "ai.settings"), ("admin", "ai.use"), ("sender", "ai.use")}
    o = new_org(su)
    owner = api(o)
    enable(owner, ["compose", "newsletter_draft"])
    for role in ("admin", "sender"):
        c = api(o, role)
        assert c.get("/api/ai/settings").status_code == 403
        assert c.put("/api/ai/settings", json={"enabled": False}).status_code == 403
        assert c.post("/api/ai/compose", json={"instructions": "x"}).status_code == 200
        assert c.get("/api/ai/features").json()["enabled"] is True
    claude["reply"] = lambda body: {"subject": "N", "preheader": "", "blocks": []}
    assert api(o, "sender").post("/api/ai/newsletter-draft", json={"topic": "x"}).status_code == 200
    v = api(o, "viewer")
    r = v.post("/api/ai/compose", json={"instructions": "x"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert v.get("/api/ai/features").json()["reason"] == "forbidden"
    assert v.put("/api/ai/settings", json={"enabled": False}).status_code == 403
    assert v.get("/api/ai/usage").status_code == 200          # usage.read
    # CSRF-Schutz gilt auch hier
    owner = api(o, "owner")
    del owner.headers["X-CCM-Request"]
    assert owner.post("/api/ai/compose", json={"instructions": "x"}).status_code == 403
