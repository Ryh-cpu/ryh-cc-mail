"""Browser-Push (ab 2.13.0): Verschlüsselung nach RFC 8291 (Gegenprobe mit Entschlüsselung), VAPID-Token, Auslösen bei neuer
Post nur für berechtigte Personen, ungültige Anmeldungen werden entfernt. Push-Dienst simuliert (httpx.MockTransport)."""
from __future__ import annotations

import json
import struct

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ccm import webpush as P
from .conftest import make_org
from .test_migration import as_worker, mailbox


def _hkdf(salt, ikm, info, n):
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)


class Browser:
    """Empfängerseite: Schlüsselpaar wie im Browser, entschlüsselt aes128gcm."""

    def __init__(self):
        self.k = ec.generate_private_key(ec.SECP256R1())
        self.pub = self.k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.auth = b"0123456789abcdef"

    def sub(self, endpoint="https://fcm.googleapis.com/fcm/send/abc"):
        return {"endpoint": endpoint, "p256dh": P.b64u(self.pub), "auth": P.b64u(self.auth)}

    def decrypt(self, body: bytes) -> bytes:
        salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
        as_pub = body[21:21 + idlen]
        assert rs == 4096
        secret = self.k.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
        ikm = _hkdf(self.auth, secret, b"WebPush: info\x00" + self.pub + as_pub, 32)
        cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
        nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        pt = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
        assert pt.endswith(b"\x02")
        return pt[:-1]


@pytest.fixture
def vapid(monkeypatch):
    pub, priv = P.generate_keys()
    monkeypatch.setenv("CCM_VAPID_PUBLIC_KEY", pub)
    monkeypatch.setenv("CCM_VAPID_PRIVATE_KEY", priv)
    calls, st = [], {"status": 201}

    def h(req: httpx.Request):
        calls.append(req)
        return httpx.Response(st["status"])
    monkeypatch.setattr(P, "TRANSPORT", httpx.MockTransport(h))
    return {"pub": pub, "calls": calls, "st": st}


def test_encrypt_and_vapid(vapid):
    b = Browser()
    assert P.send(b.sub(), {"t": "mail", "n": 2}) == "ok"
    req = vapid["calls"][-1]
    assert req.headers["content-encoding"] == "aes128gcm" and req.headers["ttl"] == "3600"
    assert json.loads(b.decrypt(req.content)) == {"t": "mail", "n": 2}
    auth = req.headers["authorization"]
    tok = auth.split("t=")[1].split(",")[0]
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), P.ub64u(vapid["pub"]))
    claims = jwt.decode(tok, pub, algorithms=["ES256"], audience="https://fcm.googleapis.com")
    assert claims["sub"].startswith("https://") and auth.endswith(f"k={vapid['pub']}")
    vapid["st"]["status"] = 410
    assert P.send(b.sub(), {"t": "mail"}) == "gone"


def test_push_on_new_mail_only_to_readers(su, vapid):
    from ccm import w_webmail as W
    o = make_org(su, "push-org")
    mb = mailbox(su, o["org"])
    other = make_org(su, "push-other")
    su.execute("INSERT INTO ccm.mailbox_members(org_id, mailbox_id, user_id, can_read) VALUES (%s,%s,%s,true)",
               (o["org"], mb, o["user"]))
    b = Browser()
    s = b.sub()
    for org, user, ep in ((o["org"], o["user"], s["endpoint"]), (other["org"], other["user"], s["endpoint"] + "x")):
        su.execute("INSERT INTO ccm.webmail_push_subscriptions(org_id, user_id, endpoint, p256dh, auth) VALUES (%s,%s,%s,%s,%s)",
                   (org, user, ep, s["p256dh"], s["auth"]))
    before = {"uidvalidity": 7, "uidnext": 10}
    with as_worker():
        _run(W, mb, before, b, s, vapid, su, o)


def _run(W, mb, before, b, s, vapid, su, o):
    assert W.push_new_mail(mb, None, {"INBOX": {"uidvalidity": 7, "uidnext": 12}}) == 0          # erster Abgleich
    assert W.push_new_mail(mb, before, {"INBOX": {"uidvalidity": 8, "uidnext": 12}}) == 0        # neue UIDVALIDITY
    assert W.push_new_mail(mb, before, {"INBOX": {"uidvalidity": 7, "uidnext": 13}}) == 1
    assert len(vapid["calls"]) == 1 and str(vapid["calls"][0].url) == s["endpoint"]               # nur die Leserin
    assert json.loads(b.decrypt(vapid["calls"][0].content)) == {"t": "mail", "n": 3, "mb": str(mb)}
    vapid["st"]["status"] = 404
    W.push_new_mail(mb, before, {"INBOX": {"uidvalidity": 7, "uidnext": 11}})
    assert su.execute("SELECT count(*) AS n FROM ccm.webmail_push_subscriptions WHERE user_id = %s",
                      (o["user"],)).fetchone()["n"] == 0
