"""Konten in der eigenen Anmeldung (Zitadel-Instanz auth.ccmail.beryh.com) für Einladungen anlegen.

Nur Anlegen fehlender Konten, nie Ändern, Zusammenführen oder Verknüpfen. Die Zuordnung in RyhCC Mail bleibt (iss, sub);
eine Einladung bindet weiterhin über Einladungstoken + von der Anmeldung bestätigte E-Mail-Adresse (ccm.invite_reject_reason).

- Dienstkonto "ccm-provisioner" (Maschinenbenutzer) mit der Rolle ORG_USER_MANAGER nur in der Kundenorganisation der Instanz;
  Token CCM_ZITADEL_PAT (nur .env). Kein Instanz-Administrator.
- Neue Konten: E-Mail unbestätigt, kein Passwort → Zitadel versendet selbst eine Einrichtungs-Mail mit Code (System-Domain);
  beim ersten Anmelden setzt die Person ihr Passwort, die Adresse gilt damit als bestätigt, danach ist MFA Pflicht.
- Verwendet die Management-API v1 (ImportHumanUser), weil nur sie die Einrichtungs-Mail auslöst (v2 AddHumanUser nicht).
"""
from __future__ import annotations

import os

import httpx

_transport: httpx.BaseTransport | None = None      # nur Tests
_ZLANG = {"de": "de", "en": "en", "vi": "en"}        # Zitadel kennt (noch) kein Vietnamesisch → englische Masken/Mails


def configured() -> bool:
    return all(os.environ.get(k) for k in ("CCM_ZITADEL_API", "CCM_ZITADEL_PAT", "CCM_ZITADEL_ORG_ID"))


def _client() -> httpx.Client:
    headers = {"Authorization": f"Bearer {os.environ['CCM_ZITADEL_PAT']}", "x-zitadel-orgid": os.environ["CCM_ZITADEL_ORG_ID"],
               "Accept": "application/json"}
    host = os.environ.get("CCM_ZITADEL_HOST")
    if host:
        headers["Host"] = host          # Instanz wird über den Hostnamen bestimmt (interner Aufruf http://zitadel:8080)
    return httpx.Client(base_url=os.environ["CCM_ZITADEL_API"].rstrip("/"), headers=headers, timeout=15, transport=_transport)


def _find(h: httpx.Client, email: str) -> str | None:
    r = h.post("/v2/users", json={"queries": [{"emailQuery": {"emailAddress": email, "method": "TEXT_QUERY_METHOD_EQUALS_IGNORE_CASE"}},
                                              {"organizationIdQuery": {"organizationId": os.environ["CCM_ZITADEL_ORG_ID"]}}]})
    r.raise_for_status()
    res = r.json().get("result") or []
    return res[0].get("userId") if res else None


def ensure_account(email: str, lang: str) -> tuple[str, str | None]:
    """-> (status, zitadel_user_id): status 'created' | 'exists' | 'not_configured' | 'failed'. Wirft nie."""
    if not configured():
        return "not_configured", None
    email = email.strip().lower()
    local = email.split("@", 1)[0][:60] or "user"
    try:
        with _client() as h:
            uid = _find(h, email)
            if uid:
                return "exists", uid
            r = h.post("/management/v1/users/human/_import", json={
                "userName": email,
                "profile": {"firstName": local, "lastName": "-", "displayName": email, "preferredLanguage": _ZLANG.get(lang, "en")},
                "email": {"email": email, "isEmailVerified": False},
                "passwordChangeRequired": False})
            if r.status_code == 409:                      # zeitgleich angelegt
                return "exists", _find(h, email)
            r.raise_for_status()
            return "created", r.json().get("userId")
    except (httpx.HTTPError, ValueError, KeyError):
        return "failed", None


def update_name(user_id: str, given: str, family: str) -> str:
    """Namen eines bestehenden Kontos setzen (Profil, keine E-Mail/Anmeldedaten). -> 'updated'|'not_configured'|'failed'."""
    if not configured():
        return "not_configured"
    try:
        with _client() as h:
            r = h.put(f"/v2/users/human/{user_id}", json={"profile": {
                "givenName": given, "familyName": family, "displayName": f"{given} {family}".strip()}})
            r.raise_for_status()
            return "updated"
    except (httpx.HTTPError, ValueError):
        return "failed"
