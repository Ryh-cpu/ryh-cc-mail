"""Abmelde-Links (RFC 8058 One-Click). Token = HMAC-SHA256(CCM_UNSUB_KEY, "v1:org:email_norm:scope"), base64url ohne Padding.
Gemeinsame Schnittstelle: Strang Kampagnen erzeugt Header, Strang Kontakte verarbeitet /u/... (API und Seite)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
SCOPES = ("marketing", "all")


def _key() -> bytes:
    k = os.environ.get("CCM_UNSUB_KEY", "")
    if len(k) < 32:
        raise RuntimeError("CCM_UNSUB_KEY fehlt")
    return k.encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def email_ref(email_norm: str) -> str:
    """Adresse im Link nicht im Klartext: base64url der Adresse (kein Geheimnis, nur nicht lesbar in Logs Dritter)."""
    return _b64(email_norm.encode())


def decode_ref(ref: str) -> str:
    return base64.urlsafe_b64decode(ref + "=" * (-len(ref) % 4)).decode()


def token(org_id: str, email_norm: str, scope: str = "marketing") -> str:
    assert scope in SCOPES
    return _b64(hmac.new(_key(), f"v1:{org_id}:{email_norm}:{scope}".encode(), hashlib.sha256).digest()[:24])


def verify(org_id: str, email_norm: str, scope: str, tok: str) -> bool:
    return scope in SCOPES and hmac.compare_digest(token(org_id, email_norm, scope), tok or "")


def url(org_id: str, email_norm: str, scope: str = "marketing") -> str:
    return f"{PUBLIC_URL}/u/{org_id}/{scope}/{email_ref(email_norm)}/{token(org_id, email_norm, scope)}"


def headers(org_id: str, email_norm: str, scope: str = "marketing") -> dict[str, str]:
    """List-Unsubscribe mit One-Click (POST auf dieselbe URL)."""
    return {"List-Unsubscribe": f"<{url(org_id, email_norm, scope)}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
