"""Resend-Anbindung: Versand eines Jobs mit festem Idempotency-Key; Prüfung der Webhook-Signatur (Svix).
Fehler werden eingeteilt: retry (429, 5xx, Netzwerk, gleichzeitige Idempotenz-Anfrage) oder failed (alles andere)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import time

import httpx

API = "https://api.resend.com"


def send(api_key: str, payload: dict, idempotency_key: str, transport: httpx.BaseTransport | None = None) -> tuple[str, str | None, str | None]:
    """-> (outcome 'sent'|'retry'|'failed', provider_email_id, error_code)"""
    try:
        with httpx.Client(timeout=30, transport=transport) as h:
            r = h.post(f"{API}/emails", json=payload,
                       headers={"Authorization": f"Bearer {api_key}", "Idempotency-Key": idempotency_key})
    except httpx.HTTPError as e:
        return "retry", None, f"network:{type(e).__name__}"
    if r.status_code < 300:
        try:
            return "sent", r.json()["id"], None
        except (ValueError, KeyError):
            return "retry", None, "bad_response"
    name = ""
    try:
        name = (r.json() or {}).get("name") or ""
    except ValueError:
        pass
    if r.status_code == 409 and name == "concurrent_idempotent_requests":
        return "retry", None, name
    if r.status_code in (429,) and name in ("daily_quota_exceeded", "monthly_quota_exceeded"):
        return "retry", None, name
    if r.status_code == 429 or r.status_code >= 500:
        return "retry", None, f"http_{r.status_code}"
    return "failed", None, (name or f"http_{r.status_code}")[:100]


def verify_webhook(secret: str, msg_id: str, timestamp: str, body: bytes, signature_header: str, tolerance: int = 300) -> bool:
    """Svix: HMAC-SHA256 über 'id.timestamp.body', Schlüssel = base64 nach 'whsec_'. Mehrere Signaturen 'v1,<sig>' möglich."""
    if not (secret and msg_id and timestamp and signature_header):
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > tolerance:
        return False
    key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    expected = base64.b64encode(hmac.new(key, f"{msg_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()).decode()
    for part in signature_header.split():
        version, _, sig = part.partition(",")
        if version == "v1" and hmac.compare_digest(sig, expected):
            return True
    return False
