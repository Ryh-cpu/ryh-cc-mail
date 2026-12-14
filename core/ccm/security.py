"""Sicherheitsbausteine (Muster aus ryh-cc/core/cc_core/crypto.py, geprüft und angepasst):
- Tokens (Sitzung, OIDC-State): 32 Byte Zufall, in der DB nur SHA-256
- Geheimnisse (Provider-Schlüssel): AES-256-GCM, Schlüssel CCM_SECRET_KEY (32 Byte, base64), AAD bindet an den Datensatz
- IP nur gekürzt (/24, /48)
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Fail(Exception):
    def __init__(self, status: int, code: str, details: dict | None = None):
        super().__init__(code)
        self.status, self.code, self.details = status, code, details


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


def _key(env=os.environ) -> bytes:
    raw = base64.b64decode(env["CCM_SECRET_KEY"])
    if len(raw) != 32:
        raise RuntimeError("CCM_SECRET_KEY muss 32 Byte haben")
    return raw


def seal(plain: str, aad: str, env=os.environ) -> bytes:
    nonce = secrets.token_bytes(12)
    return b"\x01" + nonce + AESGCM(_key(env)).encrypt(nonce, plain.encode(), aad.encode())


def unseal(blob: bytes, aad: str, env=os.environ) -> str:
    if not blob or blob[:1] != b"\x01":
        raise ValueError("unbekanntes Format")
    return AESGCM(_key(env)).decrypt(blob[1:13], blob[13:], aad.encode()).decode()


def ip_prefix(ip: str | None) -> str | None:
    if not ip:
        return None
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    net = ipaddress.ip_network(f"{a}/{24 if a.version == 4 else 48}", strict=False)
    return str(net.network_address)


def fingerprint(*parts) -> bytes:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).digest()
