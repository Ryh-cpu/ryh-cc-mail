"""KI über OpenAI (2.12.0): Anbieterwahl, Modelle vom Betreiber, Bestätigung je Anbieter, Verbrauch je Organisation.
OpenAI ist hier simuliert (httpx.MockTransport) – kein Nachweis der echten Anbindung."""
from __future__ import annotations

import json

import httpx
import pytest

from ccm import ai as A
from .conftest import make_org


@pytest.fixture
def openai(monkeypatch, su):
    monkeypatch.setenv("CCM_AI_ENABLED", "1")
    monkeypatch.setenv("CCM_AI_OPENAI_KEY", "sk-test-not-real-0000000000")
    monkeypatch.setenv("CCM_AI_OPENAI_MODEL", "model-a")
    monkeypatch.setenv("CCM_AI_OPENAI_MODELS", "model-a,model-b")
    for k in ("CCM_AI_DEFAULT_PROVIDER", "CCM_AI_PROVIDER", "CCM_AI_ANTHROPIC_KEY", "CCM_AI_RATE_PER_MIN"):
        monkeypatch.delenv(k, raising=False)
    su.execute("""UPDATE ccm.plans SET features = coalesce(features, '{}'::jsonb) || '{"ai": true}'::jsonb""")
    calls = []

    def h(req: httpx.Request):
        calls.append({"url": str(req.url), "headers": dict(req.headers), "body": json.loads(req.content)})
        return httpx.Response(200, json={"model": json.loads(req.content)["model"],
                                         "choices": [{"message": {"content": json.dumps({"subject": "Hallo", "body_html": "<p>x</p>"})}}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 40}})
    monkeypatch.setattr(A, "TRANSPORT", httpx.MockTransport(h))
    return calls


def test_openai_default_off_until_enabled_per_org_and_feature(su, api, openai):
    o = make_org(su, "ai-oa")
    c = api(o)
    f = c.get("/api/ai/features").json()
    assert f["enabled"] is False and f["reason"] == "ai_disabled"
    s = c.get("/api/ai/settings").json()
    assert s["provider"] == "openai" and s["models"] == ["model-a", "model-b"]
    assert s["dpa_version_current"] == A.DPA_VERSIONS["openai"]
    # alte (Anthropic-)Bestätigung gilt nicht für OpenAI
    r = c.put("/api/ai/settings", json={"enabled": True, "confirm_data_processing": {"accepted": True, "version": A.DPA_VERSIONS["anthropic"]}})
    assert r.status_code == 409 and r.json()["error"] == "ai_dpa_version_mismatch"
    r = c.put("/api/ai/settings", json={"enabled": True, "allowed_features": ["compose"], "model": "model-b",
                                        "confirm_data_processing": {"accepted": True, "version": A.DPA_VERSIONS["openai"]}})
    assert r.status_code == 200 and r.json()["dpa_confirmed"] and r.json()["model"] == "model-b"
    assert c.put("/api/ai/settings", json={"model": "gpt-unknown"}).status_code == 422
    f = c.get("/api/ai/features").json()["features"]
    assert f["compose"]["enabled"] and f["translate"]["reason"] == "ai_feature_not_allowed"
    assert f["summarise"]["reason"] in ("ai_feature_not_allowed", "ai_mail_content_not_allowed")

    r = c.post("/api/ai/compose", json={"instructions": "Kurze Einladung"})
    assert r.status_code == 200, r.text
    call = openai[-1]
    assert call["url"] == "https://api.openai.com/v1/chat/completions"
    assert call["headers"]["authorization"] == "Bearer sk-test-not-real-0000000000"
    assert call["body"]["model"] == "model-b" and call["body"]["store"] is False
    assert call["body"]["messages"][0]["role"] == "system"
    u = su.execute("SELECT requests, tokens_in, tokens_out FROM ccm.ai_usage WHERE org_id = 'ai-oa'").fetchone()
    assert (u["requests"], u["tokens_in"], u["tokens_out"]) == (1, 100, 40)


def test_openai_without_key_or_model_unavailable(su, api, openai, monkeypatch):
    monkeypatch.delenv("CCM_AI_OPENAI_MODEL")
    monkeypatch.delenv("CCM_AI_OPENAI_MODELS")
    assert A.provider_for({"provider": "openai"}) is None
    monkeypatch.setenv("CCM_AI_OPENAI_MODEL", "model-a")
    monkeypatch.delenv("CCM_AI_OPENAI_KEY")
    assert A.provider_for({"provider": "openai"}) is None
