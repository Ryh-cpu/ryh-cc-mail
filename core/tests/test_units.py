"""Einheitstests ohne Datenbank: Bereinigung, Platzhalter, Kopfzeilen, CSV, Webhook-Signatur, Resend-Fehlerklassen."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

import httpx
import pytest

from ccm import content as C
from ccm import csvimport, resend
from ccm.security import Fail


def test_clean_html_strips_active_content():
    out = C.clean_html('<p onclick="x()">Hi<script>alert(1)</script><img src=x onerror=y><a href="javascript:z()">l</a>'
                       '<a href="https://ok.test">ok</a></p>')
    assert "script" not in out and "onerror" not in out and "onclick" not in out and "javascript:" not in out and "<img" not in out
    assert 'href="https://ok.test"' in out


def test_placeholders_escaped_in_html():
    vals = C.values_for({"first_name": "<b>Lan</b>", "email": "l@x.test"}, "Org")
    assert C.fill("<p>Hi {{first_name}}</p>", vals, escape=True) == "<p>Hi &lt;b&gt;Lan&lt;/b&gt;</p>"
    assert C.values_for({}, "Org")["salutation"] == "Hello"


def test_header_injection_rejected():
    with pytest.raises(ValueError):
        C.safe_header("Hi\r\nBcc: evil@x.test")


def test_csv_parse_map_and_defuse():
    data = "E-Mail;Vorname;Tags\nlan@x.test;=cmd();a|b\nbad;Mai;\nlan@x.test;dup;\n".encode("utf-8-sig")
    cols, rows = csvimport.parse(data)
    mapping = csvimport.suggest(cols)
    assert mapping == {"E-Mail": "email", "Vorname": "first_name", "Tags": "tags"}
    good, errors = csvimport.records(rows, mapping)
    assert len(good) == 1 and good[0]["first_name"] == "cmd()" and good[0]["tags"] == ["a", "b"]
    assert {e["code"] for e in errors} == {"email_invalid", "duplicate_in_file"}


def test_csv_limits():
    with pytest.raises(Fail):
        csvimport.parse(b"x" * (csvimport.MAX_BYTES + 1))
    with pytest.raises(Fail):
        csvimport.suggest(["name", "phone"])


def _sign(secret_b64: str, mid: str, ts: str, body: bytes) -> str:
    sig = base64.b64encode(hmac.new(base64.b64decode(secret_b64), f"{mid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    return f"v1,{sig}"


def test_webhook_signature():
    secret = base64.b64encode(b"k" * 24).decode()
    ts, body = str(int(time.time())), b'{"type":"email.delivered"}'
    assert resend.verify_webhook("whsec_" + secret, "msg_1", ts, body, _sign(secret, "msg_1", ts, body))
    assert not resend.verify_webhook("whsec_" + secret, "msg_1", ts, body + b" ", _sign(secret, "msg_1", ts, body))
    old = str(int(time.time()) - 3600)
    assert not resend.verify_webhook("whsec_" + secret, "msg_1", old, body, _sign(secret, "msg_1", old, body))


@pytest.mark.parametrize("status,body,expected", [
    (200, {"id": "re_1"}, "sent"), (429, {"name": "rate_limit_exceeded"}, "retry"), (503, {}, "retry"),
    (409, {"name": "concurrent_idempotent_requests"}, "retry"), (409, {"name": "invalid_idempotent_request"}, "failed"),
    (422, {"name": "validation_error"}, "failed")])
def test_resend_outcomes(status, body, expected):
    seen = {}

    def handler(req: httpx.Request):
        seen["key"] = req.headers.get("idempotency-key")
        return httpx.Response(status, json=body)
    outcome, _, _ = resend.send("k", {"to": ["x@y.test"]}, "ccm-123", transport=httpx.MockTransport(handler))
    assert outcome == expected and seen["key"] == "ccm-123"


def test_inbound_html_and_images():
    raw = '<div onclick="x"><script>1</script><img src="https://t.test/p.gif"><a href="javascript:a()">l</a><form><input></form>Hi</div>'
    out = C.clean_inbound_html(raw)
    assert "script" not in out and "onclick" not in out and "javascript:" not in out and "<form" not in out
    blocked, n = C.block_images(out)
    assert n == 1 and "<img" not in blocked


def test_subject_helpers_and_addr():
    assert C.subject_key("AW: Re: Fwd:  Hello  World") == "hello world"
    assert C.reply_subject("Re: Hello") == "Re: Hello"
    assert C.parse_addr('"Lan Nguyen" <Lan@X.test>') == ("Lan Nguyen", "lan@x.test")
    assert C.parse_addr("a@b.test") == (None, "a@b.test")


def test_worker_auth_and_threading_ids():
    from ccm import worker
    h = {"Authentication-Results": "mx; spf=pass smtp.mailfrom=x; dkim=fail; dmarc=fail"}
    assert worker._auth(h) == {"spf": "pass", "dkim": "fail", "dmarc": "fail"}
    assert worker._CCM_ID.match("<ccm-0b0c6f7e-1d2a-4f3b-9c8d-0123456789ab@notify.x.test>")
