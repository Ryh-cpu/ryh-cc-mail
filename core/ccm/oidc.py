"""Anmeldung über Ryh Identity (Zitadel, OIDC Authorization Code + PKCE, vertraulicher Client, Backend-for-Frontend).
Der Browser bekommt nie ein Token; der Server prüft das ID-Token (Signatur über JWKS, iss, aud, exp, nonce, azp)."""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt

_disc: dict = {}
_jwks: dict = {"at": 0.0, "client": None}


def issuer() -> str:
    return os.environ["CCM_OIDC_ISSUER"].rstrip("/")


def discovery() -> dict:
    if not _disc:
        with httpx.Client(timeout=10) as h:
            d = h.get(f"{issuer()}/.well-known/openid-configuration").raise_for_status().json()
        if d.get("issuer", "").rstrip("/") != issuer():
            raise RuntimeError("OIDC issuer mismatch")
        _disc.update(d)
    return _disc


def _jwk_client() -> jwt.PyJWKClient:
    if _jwks["client"] is None or time.time() - _jwks["at"] > 3600:
        _jwks["client"] = jwt.PyJWKClient(discovery()["jwks_uri"], cache_keys=True)
        _jwks["at"] = time.time()
    return _jwks["client"]


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(state: str, nonce: str, challenge: str) -> str:
    q = {"client_id": os.environ["CCM_OIDC_CLIENT_ID"], "response_type": "code", "redirect_uri": os.environ["CCM_OIDC_REDIRECT"],
         "scope": "openid email profile urn:zitadel:iam:user:resourceowner", "state": state, "nonce": nonce,
         "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"}
    return f"{discovery()['authorization_endpoint']}?{urlencode(q)}"


def exchange(code: str, verifier: str) -> dict:
    with httpx.Client(timeout=15) as h:
        r = h.post(discovery()["token_endpoint"],
                   data={"grant_type": "authorization_code", "code": code, "redirect_uri": os.environ["CCM_OIDC_REDIRECT"],
                         "code_verifier": verifier},
                   auth=(os.environ["CCM_OIDC_CLIENT_ID"], os.environ["CCM_OIDC_CLIENT_SECRET"]))
    r.raise_for_status()
    return r.json()


def verify_id_token(id_token: str, nonce: str) -> dict:
    key = _jwk_client().get_signing_key_from_jwt(id_token).key
    claims = jwt.decode(id_token, key, algorithms=["RS256", "ES256", "EdDSA"], audience=os.environ["CCM_OIDC_CLIENT_ID"],
                        issuer=discovery()["issuer"], options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]}, leeway=30)
    if not secrets.compare_digest(claims.get("nonce", ""), nonce):
        raise jwt.InvalidTokenError("nonce")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != os.environ["CCM_OIDC_CLIENT_ID"]:
        raise jwt.InvalidTokenError("azp")
    return claims


def end_session_url() -> str:
    q = {"client_id": os.environ["CCM_OIDC_CLIENT_ID"], "post_logout_redirect_uri": os.environ["CCM_PUBLIC_URL"].rstrip("/") + "/"}
    return f"{discovery().get('end_session_endpoint', issuer() + '/oidc/v1/end_session')}?{urlencode(q)}"
