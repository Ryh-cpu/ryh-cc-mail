#!/usr/bin/env python3
"""RyhCC Mail in Ryh Identity (Zitadel v4) einrichten. Läuft auf ryh-identity-01 als root, nur Standardbibliothek.
Legt nur NEUE Objekte an und ändert nichts Bestehendes außerhalb davon:
  - Projekt "RyhCC Mail" in der Organisation BeRyh (Rollen owner/admin/sender/viewer, Rollenprüfung an)
  - OIDC-Web-App (Code + PKCE, Client-Secret Basic) mit Redirect https://ccmail.beryh.com/auth/callback
  - je Kundenorganisation (z. B. "SheSlays"): Organisation anlegen, Projekt dorthin freigeben, eigene Login-Richtlinie
    mit MFA-Pflicht, ohne Selbstregistrierung
Standard ist eine Vorschau (ändert nichts). Mit --apply wird ausgeführt. Wiederholbar.
Das Client-Secret wird nie ausgegeben, nur in /root/ryhccmail-oidc.secret (0600) geschrieben, und nur beim Anlegen der App.
  python3 setup-zitadel.py --customer-org SheSlays [--apply]"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

# Pfade per Umgebung änderbar: so läuft das Skript auch auf ryh-ccmail-01 (deploy/golive.sh) gegen die öffentliche API.
PAT_FILE = os.environ.get("ZITADEL_PAT_FILE", "/root/.ryh-identity-admin.pat")
ENV_FILE = os.environ.get("ZITADEL_ENV_FILE", "/opt/ryh-identity/.env")
SECRET_OUT = os.environ.get("ZITADEL_SECRET_OUT", "/root/ryhccmail-oidc.secret")
RESULT_OUT = os.environ.get("ZITADEL_RESULT_OUT", "")   # optional: JSON mit IDs (keine Geheimnisse)
PROJECT = "RyhCC Mail"
APP = "ryhcc-mail-web"
HOST = "https://ccmail.beryh.com"
ROLES = [("owner", "Owner"), ("admin", "Admin"), ("sender", "Sender"), ("viewer", "Viewer")]
EQ = "TEXT_QUERY_METHOD_EQUALS"


def env() -> dict:
    out = {}
    for line in open(ENV_FILE, encoding="utf-8"):
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.rstrip("\n").split("=", 1)
            out[k] = v.strip().strip('"')
    return out


BASE = os.environ.get("ZITADEL_BASE") or "https://" + env()["ZITADEL_DOMAIN"]
TOKEN = open(PAT_FILE, encoding="utf-8").read().strip()


def call(method: str, path: str, body: dict | None = None, org: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json", "Accept": "application/json"}
    if org:
        headers["x-zitadel-orgid"] = org
    req = urllib.request.Request(BASE + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        sys.exit(f"FEHLER {method} {path}: HTTP {e.code} {detail}")


def find_org(name: str) -> str | None:
    r = call("POST", "/admin/v1/orgs/_search", {"queries": [{"nameQuery": {"name": name, "method": EQ}}]})
    hits = r.get("result") or []
    if len(hits) > 1:
        sys.exit(f"Mehrere Organisationen heißen {name!r} – abgebrochen.")
    return hits[0]["id"] if hits else None


def write_secret(client_id: str, secret: str):
    old = os.umask(0o077)
    with open(SECRET_OUT, "w", encoding="utf-8") as fh:
        fh.write(f"CCM_OIDC_CLIENT_ID={client_id}\nCCM_OIDC_CLIENT_SECRET={secret}\n")
    os.umask(old)
    os.chmod(SECRET_OUT, 0o600)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--customer-org", action="append", default=[], help="Kundenorganisation, mehrfach möglich")
    ap.add_argument("--home-org", default="BeRyh")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--new-secret", action="store_true", help="App vorhanden, Secret unbekannt: neues Client-Secret erzeugen")
    a = ap.parse_args()
    do = a.apply
    print(f"Modus: {'AUSFÜHREN' if do else 'VORSCHAU (ändert nichts)'}  Ziel: {BASE}")

    home = find_org(a.home_org)
    if not home:
        sys.exit(f"Organisation {a.home_org!r} nicht gefunden.")
    print(f"Organisation {a.home_org}: {home} (bleibt unverändert)")

    # Projekt
    r = call("POST", "/management/v1/projects/_search", {"queries": [{"nameQuery": {"name": PROJECT, "method": EQ}}]}, org=home)
    proj = (r.get("result") or [{}])[0].get("id")
    if proj:
        print(f"Projekt {PROJECT!r}: vorhanden ({proj})")
    elif do:
        proj = call("POST", "/management/v1/projects", {"name": PROJECT, "projectRoleAssertion": True, "projectRoleCheck": True,
                                                        "hasProjectCheck": True}, org=home)["id"]
        print(f"Projekt {PROJECT!r}: angelegt ({proj})")
    else:
        print(f"Projekt {PROJECT!r}: würde angelegt (Rollenprüfung an)")

    # Rollen
    if proj:
        have = {x["key"] for x in call("POST", f"/management/v1/projects/{proj}/roles/_search", {}, org=home).get("result") or []}
        for key, disp in ROLES:
            if key in have:
                continue
            if do:
                call("POST", f"/management/v1/projects/{proj}/roles", {"roleKey": key, "displayName": disp}, org=home)
            print(f"Rolle {key}: {'angelegt' if do else 'würde angelegt'}")
    else:
        print("Rollen owner/admin/sender/viewer: würden angelegt")

    # OIDC-App
    app_id = client_id = None
    if proj:
        apps = call("POST", f"/management/v1/projects/{proj}/apps/_search",
                    {"queries": [{"nameQuery": {"name": APP, "method": EQ}}]}, org=home).get("result") or []
        if apps:
            app_id, client_id = apps[0]["id"], (apps[0].get("oidcConfig") or {}).get("clientId")
            print(f"App {APP}: vorhanden (client_id {client_id})")
            if a.new_secret and do and not os.path.exists(SECRET_OUT):
                r = call("POST", f"/management/v1/projects/{proj}/apps/{app_id}/oidc_config/_generate_client_secret", {}, org=home)
                write_secret(client_id, r["clientSecret"])
                print(f"App {APP}: neues Client-Secret erzeugt; nur in {SECRET_OUT}")
    if not app_id:
        if do and proj:
            r = call("POST", f"/management/v1/projects/{proj}/apps/oidc", {
                "name": APP, "redirectUris": [f"{HOST}/auth/callback"], "postLogoutRedirectUris": [f"{HOST}/"],
                "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"], "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
                "appType": "OIDC_APP_TYPE_WEB", "authMethodType": "OIDC_AUTH_METHOD_TYPE_BASIC", "devMode": False,
                "accessTokenType": "OIDC_TOKEN_TYPE_JWT", "idTokenRoleAssertion": True, "idTokenUserinfoAssertion": True,
                "clockSkew": "0s"}, org=home)
            app_id, client_id = r["appId"], r["clientId"]
            write_secret(client_id, r["clientSecret"])
            print(f"App {APP}: angelegt (client_id {client_id}); Secret nur in {SECRET_OUT}")
        else:
            print(f"App {APP}: würde angelegt (Web, Code+PKCE, Redirect {HOST}/auth/callback)")

    result = {"project_id": proj, "app_id": app_id, "client_id": client_id, "orgs": {}}
    # Kundenorganisationen
    for name in a.customer_org:
        org = find_org(name)
        if org:
            print(f"Organisation {name}: vorhanden ({org})")
        elif do:
            org = call("POST", "/v2/organizations", {"name": name})["organizationId"]
            print(f"Organisation {name}: angelegt ({org})")
        else:
            print(f"Organisation {name}: würde angelegt")
        if not org:
            print(f"  Projektfreigabe und MFA-Richtlinie für {name}: würden eingerichtet")
            continue
        if proj:
            grants = call("POST", f"/management/v1/projects/{proj}/grants/_search", {}, org=home).get("result") or []
            if any(g.get("grantedOrgId") == org for g in grants):
                print(f"  Projektfreigabe an {name}: vorhanden")
            elif do:
                call("POST", f"/management/v1/projects/{proj}/grants", {"grantedOrgId": org, "roleKeys": [k for k, _ in ROLES]}, org=home)
                print(f"  Projektfreigabe an {name}: angelegt")
            else:
                print(f"  Projektfreigabe an {name}: würde angelegt")
        pol = call("GET", "/management/v1/policies/login", org=org).get("policy") or {}
        body = {k: pol.get(k) for k in ("allowUsernamePassword", "allowExternalIdp", "passwordlessType", "hidePasswordReset",
                                        "ignoreUnknownUsernames", "defaultRedirectUri", "passwordCheckLifetime",
                                        "externalLoginCheckLifetime", "mfaInitSkipLifetime", "secondFactorCheckLifetime",
                                        "multiFactorCheckLifetime", "allowDomainDiscovery", "disableLoginWithEmail",
                                        "disableLoginWithPhone") if pol.get(k) is not None}
        body.update({"forceMfa": True, "forceMfaLocalOnly": False, "allowRegister": False, "mfaInitSkipLifetime": "0s"})
        if pol.get("isDefault", True):
            if do:
                body.update({"secondFactors": ["SECOND_FACTOR_TYPE_OTP", "SECOND_FACTOR_TYPE_U2F"],
                             "multiFactors": ["MULTI_FACTOR_TYPE_U2F_WITH_VERIFICATION"]})
                call("POST", "/management/v1/policies/login", body, org=org)
            print(f"  Login-Richtlinie {name}: {'angelegt' if do else 'würde angelegt'} (MFA Pflicht, keine Selbstregistrierung)")
        elif not pol.get("forceMfa") or pol.get("allowRegister"):
            if do:
                call("PUT", "/management/v1/policies/login", body, org=org)
            print(f"  Login-Richtlinie {name}: {'verschärft' if do else 'würde verschärft'} (MFA Pflicht)")
        else:
            print(f"  Login-Richtlinie {name}: bereits MFA-Pflicht")
        print(f"  identity_org_id für provision-org.sh: {org}")
        result["orgs"][name] = org
    if RESULT_OUT:
        with open(RESULT_OUT, "w", encoding="utf-8") as fh:
            json.dump(result, fh)


if __name__ == "__main__":
    main()
