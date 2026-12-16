"""Web Push (RFC 8030) mit Nachrichtenverschlüsselung aes128gcm (RFC 8291) und VAPID (RFC 8292), ab 2.13.0.

- Kein externer Anbieter nötig: Schlüsselpaar erzeugt der Betreiber selbst (deploy/push/gen-vapid.sh), Versand direkt an den
  Push-Dienst des Browsers (Endpunkt aus der Anmeldung, nur bekannte Push-Dienste, r_webmail._PUSH_HOSTS).
- Inhalt minimal und ohne Mailinhalt: {"t": "mail", "n": <neue Nachrichten>, "mb": <Postfach-ID>}. Betreff/Absender nie.
- Nur cryptography + PyJWT (bereits fest eingebunden).
"""
from __future__ import annotations

import base64
import json
import os
import struct
import time
from urllib.parse import urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TRANSPORT: httpx.BaseTransport | None = None        # Tests: httpx.MockTransport
TTL = 3600


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def ub64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def generate_keys() -> tuple[str, str]:
    """(öffentlich, privat) als base64url: öffentlich = unkomprimierter Punkt (65 Byte), privat = Skalar (32 Byte)."""
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64u(pub), b64u(k.private_numbers().private_value.to_bytes(32, "big"))


def configured() -> bool:
    return bool((os.environ.get("CCM_VAPID_PUBLIC_KEY") or "").strip() and (os.environ.get("CCM_VAPID_PRIVATE_KEY") or "").strip())


def _private_key() -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(ub64u(os.environ["CCM_VAPID_PRIVATE_KEY"].strip()), "big"), ec.SECP256R1())


def _hkdf(salt: bytes, ikm: bytes, info: bytes, n: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)


def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    """RFC 8291 aes128gcm, ein Datensatz."""
    ua_pub = ub64u(p256dh)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub)
    as_priv = ec.generate_private_key(ec.SECP256R1())
    as_pub = as_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    secret = as_priv.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(ub64u(auth), secret, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    ct = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!I", 4096) + bytes([len(as_pub)]) + as_pub + ct


def vapid_header(endpoint: str) -> str:
    u = urlparse(endpoint)
    sub = os.environ.get("CCM_VAPID_SUBJECT") or os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com")
    tok = jwt.encode({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": sub},
                     _private_key(), algorithm="ES256")
    return f"vapid t={tok}, k={os.environ['CCM_VAPID_PUBLIC_KEY'].strip()}"


def send(sub: dict, data: dict) -> str:
    """'ok' | 'gone' (Anmeldung ungültig → löschen) | 'failed'. Keine Antworttexte protokollieren."""
    body = encrypt(json.dumps(data, separators=(",", ":")).encode(), sub["p256dh"], sub["auth"])
    headers = {"Authorization": vapid_header(sub["endpoint"]), "Content-Encoding": "aes128gcm", "TTL": str(TTL),
               "Content-Type": "application/octet-stream", "Urgency": "normal"}
    try:
        with httpx.Client(transport=TRANSPORT, timeout=10) as cl:
            r = cl.post(sub["endpoint"], content=body, headers=headers)
    except httpx.HTTPError:
        return "failed"
    if r.status_code in (200, 201, 202):
        return "ok"
    if r.status_code in (404, 410):
        return "gone"
    return "failed"
