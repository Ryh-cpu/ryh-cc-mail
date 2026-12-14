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


def get_received(api_key: str, email_id: str, transport: httpx.BaseTransport | None = None) -> tuple[str, dict | None]:
    """Inhalt einer eingegangenen Mail. -> ('ok', data) | ('retry', None) | ('failed', None)"""
    try:
        with httpx.Client(timeout=30, transport=transport) as h:
            r = h.get(f"{API}/emails/receiving/{email_id}", headers={"Authorization": f"Bearer {api_key}"})
            if r.status_code < 300:
                data = r.json()
                atts = data.get("attachments") or []
                if atts and not all(a.get("download_url") for a in atts):
                    ra = h.get(f"{API}/emails/receiving/{email_id}/attachments", headers={"Authorization": f"Bearer {api_key}"})
                    if ra.status_code < 300:
                        listed = ra.json().get("data") or []
                        by_id = {a.get("id"): a for a in listed}
                        data["attachments"] = [{**a, **by_id.get(a.get("id"), {})} for a in atts]
                return "ok", data
    except (httpx.HTTPError, ValueError):
        return "retry", None
    return ("retry" if r.status_code == 429 or r.status_code >= 500 else "failed"), None


def download(url: str, max_bytes: int, transport: httpx.BaseTransport | None = None) -> bytes | None:
    if not url.startswith("https://"):
        return None
    with httpx.Client(timeout=60, transport=transport, follow_redirects=False) as h, h.stream("GET", url) as r:
        if r.status_code != 200:
            return None
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > max_bytes:
                return None
        return bytes(buf)
