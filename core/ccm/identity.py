"""Hilfen für Ryh Identity (Zitadel v4), ohne Administratorrechte.

- parse_claims(): Ansprüche aus einem bereits geprüften ID-Token (oidc.verify_id_token) lesen und normalisieren.
- invite_reject_reason(): dieselben Regeln wie ccm.invite_reject_reason in core/sql/040_org.sql (für Anzeige/Tests;
  verbindlich ist die Datenbankfunktion).
- map_project_roles(): optionale Abbildung der Zitadel-Projektrollen auf ccm-Rollen. Standard AUS
  (CCM_ZITADEL_ROLE_MAPPING=1 schaltet ein). Mitgliedschaften legen weiterhin Einladung bzw. Betreiber an.
- userinfo(): optionaler Abruf des UserInfo-Endpunkts mit dem Access-Token des Benutzers (kein Admin-Token).

Verwendete Ansprüche (Scope "openid email profile urn:zitadel:iam:user:resourceowner"):
  iss, sub                                     – Zuordnung des Benutzers, ausschließlich
  email, email_verified                        – nur für Einladungen (Adresse muss bestätigt sein)
  urn:zitadel:iam:user:resourceowner:id        – Zitadel-Organisation des Benutzers (orgs.identity_org_id)
  urn:zitadel:iam:org:project:roles            – Projektrollen {rolle: {org_id: org_domain}} (nur bei Rollenabbildung)
  urn:zitadel:iam:org:project:<projekt>:roles  – dieselbe Angabe projektgebunden (wird ebenfalls gelesen)
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

import httpx

RESOURCE_OWNER_ID = "urn:zitadel:iam:user:resourceowner:id"
RESOURCE_OWNER_NAME = "urn:zitadel:iam:user:resourceowner:name"
ROLES_CLAIM = "urn:zitadel:iam:org:project:roles"
_PROJECT_ROLES = re.compile(r"^urn:zitadel:iam:org:project:[0-9A-Za-z_-]+:roles$")
CCM_ROLES = ("owner", "admin", "sender", "viewer")          # absteigend nach Rechten
_RANK = {r: i for i, r in enumerate(CCM_ROLES)}


@dataclass(frozen=True)
class IdentityClaims:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool                 # nur True, wenn der Anspruch ausdrücklich true ist
    name: str
    resource_owner_id: str | None
    resource_owner_name: str | None
    roles: dict[str, dict[str, str]] = field(default_factory=dict)   # rolle -> {zitadel_org_id: org_domain}


def _bool(v) -> bool:
    return v is True or (isinstance(v, str) and v.lower() == "true")


def parse_claims(claims: dict) -> IdentityClaims:
    """Normalisiert Ansprüche. Wirft ValueError, wenn iss/sub fehlen (darf bei geprüftem Token nicht vorkommen)."""
    iss, sub = claims.get("iss"), claims.get("sub")
    if not isinstance(iss, str) or not iss or not isinstance(sub, str) or not sub:
        raise ValueError("iss/sub fehlen")
    email = claims.get("email")
    email = email.strip().lower() if isinstance(email, str) and email.strip() else None
    name = claims.get("name") or claims.get("preferred_username") or ""
    roles: dict[str, dict[str, str]] = {}
    for k, v in claims.items():
        if (k == ROLES_CLAIM or _PROJECT_ROLES.match(k)) and isinstance(v, dict):
            for role, orgs in v.items():
                if isinstance(role, str) and isinstance(orgs, dict):
                    roles.setdefault(role, {}).update({str(o): str(d) for o, d in orgs.items()})
    ro = claims.get(RESOURCE_OWNER_ID)
    ron = claims.get(RESOURCE_OWNER_NAME)
    return IdentityClaims(issuer=iss.rstrip("/"), subject=sub, email=email, email_verified=_bool(claims.get("email_verified")),
                          name=str(name)[:120], resource_owner_id=str(ro) if ro else None,
                          resource_owner_name=str(ron) if ron else None, roles=roles)


def invite_reject_reason(c: IdentityClaims, invited_email: str, org_identity_id: str | None) -> str | None:
    """Spiegel der DB-Regel (ohne Status/Ablauf der Einladung): None = Identität passt zur Einladung."""
    if not c.email_verified:
        return "invite_email_unverified"
    if not c.email or c.email != invited_email.strip().lower():
        return "invite_email_mismatch"
    if org_identity_id and c.resource_owner_id != org_identity_id:
        return "invite_org_mismatch"
    return None


def role_mapping_enabled() -> bool:
    return os.environ.get("CCM_ZITADEL_ROLE_MAPPING", "0") == "1"


def map_project_roles(c: IdentityClaims, org_identity_id: str | None, enabled: bool | None = None) -> str | None:
    """Höchste ccm-Rolle, die Zitadel dem Benutzer für die Organisation org_identity_id gewährt hat.
    Gibt None zurück, wenn ausgeschaltet (Standard), die Organisation keine identity_org_id hat oder keine Rolle passt.
    Nur Rollen, deren Grant genau zur Organisation gehört, zählen (Grant an fremde Organisation wird ignoriert)."""
    if not (role_mapping_enabled() if enabled is None else enabled) or not org_identity_id:
        return None
    found = [r for r, orgs in c.roles.items() if r in _RANK and org_identity_id in orgs]
    return min(found, key=_RANK.__getitem__) if found else None


def userinfo(endpoint: str, access_token: str, transport: httpx.BaseTransport | None = None, timeout: float = 10) -> dict:
    """UserInfo mit dem Access-Token des Benutzers. Nur verwenden, wenn das ID-Token Ansprüche nicht enthält.
    Prüft, dass die Antwort ein Objekt ist; Herkunft (sub) muss der Aufrufer mit dem ID-Token vergleichen."""
    if not endpoint.startswith("https://"):
        raise ValueError("userinfo endpoint muss https sein")
    with httpx.Client(timeout=timeout, transport=transport) as h:
        r = h.get(endpoint, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
    r.raise_for_status()
    d = r.json()
    if not isinstance(d, dict):
        raise ValueError("userinfo ungültig")
    return d


def userinfo_matches(id_claims: dict, info: dict) -> bool:
    """UserInfo darf nur verwendet werden, wenn sub übereinstimmt (OIDC Core 5.3.2)."""
    return bool(info.get("sub")) and info.get("sub") == id_claims.get("sub")
