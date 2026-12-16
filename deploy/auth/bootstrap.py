#!/usr/bin/env python3
"""Eigene Anmeldung RyhCC Mail (Zitadel-Instanz auth.ccmail.beryh.com) einrichten. Wiederholbar, nur Standardbibliothek.

Läuft über deploy/auth/setup.sh in einem Wegwerf-Container im internen Netz (http://zitadel:8080, Host-Kopf = CCM_AUTH_HOST).
Eingaben (Umgebung): AUTH_HOST, PUBLIC_HOST, OUT_DIR (/out mit bootstrap.pat), optional SMTP_PASS (Resend-Schlüssel der
System-Domain), SMTP_FROM, BRAND_PRIMARY, BRAND_LOGO (PNG/SVG-Datei), TOS_URL, PRIVACY_URL, SUPPORT_EMAIL.
Ausgaben in OUT_DIR (0600): oidc.json (nur beim Anlegen der App: client_id/client_secret), provisioner.pat (nur beim Anlegen),
result.json (IDs, Status – keine Geheimnisse). Geheimnisse werden nie ausgegeben.

  python3 bootstrap.py configure          Richtlinien, Marke, Texte, SMTP, Projekt/App, Dienstkonto
  python3 bootstrap.py user <email> [de|en|vi]   Konto anlegen (unbestätigt, ohne Passwort → Einrichtungs-Mail); gibt user_id aus

Sicherheitsvorgaben: keine Selbstregistrierung, keine externen Anbieter (später nur mit Kontoverknüpfung durch Anmeldung am
bestehenden Konto, nie automatisch über die E-Mail-Adresse), MFA Pflicht für alle, Sperre nach 10 Fehlversuchen, Passwort ≥ 12.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import uuid

API = os.environ.get("ZITADEL_INTERNAL", "http://zitadel:8080")
HOST = os.environ["AUTH_HOST"]
PUBLIC = "https://" + os.environ.get("PUBLIC_HOST", "ccmail.beryh.com")
OUT = os.environ.get("OUT_DIR", "/out")
TOKEN = open(os.path.join(OUT, "bootstrap.pat"), encoding="utf-8").read().strip()
BRAND = "RyhCC Mail"
LANGS = ["de", "en"]          # Zitadel kennt kein Vietnamesisch (Stand v4.22.0) → vi fällt auf en zurück (docs/ANMELDUNG.md)
EQ = "TEXT_QUERY_METHOD_EQUALS"
WARN: list[str] = []


class HTTPFail(Exception):
    def __init__(self, code: int, detail: str):
        super().__init__(f"HTTP {code}: {detail}")
        self.code = code


def call(method: str, path: str, body=None, org: str | None = None, raw: bytes | None = None, ctype: str | None = None,
         ok409: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json", "Host": HOST}
    data = None
    if raw is not None:
        data, headers["Content-Type"] = raw, ctype or "application/octet-stream"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if org:
        headers["x-zitadel-orgid"] = org
    req = urllib.request.Request(API + path, method=method, headers=headers, data=data)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        if ok409 and e.code == 409:
            return {"_exists": True}
        if e.code == 400 and ("NotChanged" in detail or "not changed" in detail or "not been changed" in detail):     # Wert ist bereits gesetzt (wiederholter Lauf, Startvorgaben)
            return {"_unchanged": True}
        raise HTTPFail(e.code, f"{method} {path} {detail}") from None


def soft(label: str, fn):
    """Nicht entscheidende Schritte (Texte, Logo): Fehler melden, weitermachen."""
    try:
        return fn()
    except HTTPFail as e:
        WARN.append(f"{label}: {e}")
        return None


def write_secret(name: str, value: str):
    p = os.path.join(OUT, name)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)


# ---------------------------------------------------------------- Instanz
def policies():
    call("PUT", "/admin/v1/policies/login", {
        "allowUsernamePassword": True, "allowRegister": False, "allowExternalIdp": False, "forceMfa": True,
        "forceMfaLocalOnly": False, "passwordlessType": "PASSWORDLESS_TYPE_ALLOWED", "hidePasswordReset": False,
        "ignoreUnknownUsernames": True, "defaultRedirectUri": PUBLIC + "/", "allowDomainDiscovery": False,
        "disableLoginWithEmail": False, "disableLoginWithPhone": True,
        "passwordCheckLifetime": "864000s", "externalLoginCheckLifetime": "864000s", "mfaInitSkipLifetime": "0s",
        "secondFactorCheckLifetime": "64800s", "multiFactorCheckLifetime": "43200s"})
    for t in ("SECOND_FACTOR_TYPE_OTP", "SECOND_FACTOR_TYPE_U2F"):
        call("POST", "/admin/v1/policies/login/second_factors", {"type": t}, ok409=True)
    call("POST", "/admin/v1/policies/login/multi_factors", {"type": "MULTI_FACTOR_TYPE_U2F_WITH_VERIFICATION"}, ok409=True)
    # Kein Zweitfaktor per E-Mail/SMS (schwächer): falls vorhanden entfernen
    active = call("POST", "/admin/v1/policies/login/second_factors/_search", {}).get("result") or []
    for t in ("SECOND_FACTOR_TYPE_OTP_EMAIL", "SECOND_FACTOR_TYPE_OTP_SMS"):
        if t in active:
            call("DELETE", f"/admin/v1/policies/login/second_factors/{t}")
    left = set(call("POST", "/admin/v1/policies/login/second_factors/_search", {}).get("result") or [])
    if left - {"SECOND_FACTOR_TYPE_OTP", "SECOND_FACTOR_TYPE_U2F"}:
        raise HTTPFail(0, f"unerwartete Zweitfaktoren aktiv: {sorted(left)}")
    call("PUT", "/admin/v1/policies/password/lockout", {"maxPasswordAttempts": "10", "maxOtpAttempts": "10"})
    call("PUT", "/admin/v1/policies/password/complexity",
         {"minLength": "12", "hasUppercase": True, "hasLowercase": True, "hasNumber": True, "hasSymbol": False})
    soft("notification", lambda: call("PUT", "/admin/v1/policies/notification", {"passwordChange": True}))
    call("PUT", "/admin/v1/policies/privacy", {
        "tosLink": os.environ.get("TOS_URL", ""), "privacyLink": os.environ.get("PRIVACY_URL", ""), "helpLink": "",
        "supportEmail": os.environ.get("SUPPORT_EMAIL", ""), "docsLink": "", "customLink": "", "customLinkText": ""})
    soft("languages", lambda: call("PUT", "/admin/v1/restrictions", {"allowedLanguages": {"list": LANGS}}))
    soft("default-language", lambda: call("PUT", "/admin/v1/languages/default/en"))


def branding():
    primary = os.environ.get("BRAND_PRIMARY", "#6355B9")
    call("PUT", "/admin/v1/policies/label", {
        "primaryColor": primary, "backgroundColor": "#F6F7F9", "warnColor": "#DC2626", "fontColor": "#111827",
        "primaryColorDark": primary, "backgroundColorDark": "#111827", "warnColorDark": "#F87171", "fontColorDark": "#F9FAFB",
        "hideLoginNameSuffix": True, "errorMsgPopup": False, "disableWatermark": True, "themeMode": "THEME_MODE_AUTO"})
    light = os.environ.get("BRAND_LOGO", "")
    files = {"logo": light, "logo/dark": os.environ.get("BRAND_LOGO_DARK", "") or light,
             "icon": os.environ.get("BRAND_ICON", "") or light}
    files["icon/dark"] = files["icon"]
    if not (light and os.path.isfile(light)):
        WARN.append("Logo fehlt (BRAND_LOGO) – Anmeldeseite ohne Logo")
    for kind, path in files.items():
        if not (path and os.path.isfile(path)):
            continue
        data = open(path, "rb").read()
        ext = "image/svg+xml" if path.lower().endswith(".svg") else "image/png"
        b = "----ccm" + uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"logo{os.path.splitext(path)[1]}\"\r\n"
                f"Content-Type: {ext}\r\n\r\n").encode() + data + f"\r\n--{b}--\r\n".encode()
        soft(f"asset-{kind}", lambda kind=kind, body=body, b=b: call("POST", f"/assets/v1/instance/policy/label/{kind}", raw=body,
                                                                   ctype=f"multipart/form-data; boundary={b}"))
    call("POST", "/admin/v1/policies/label/_activate", {})


def _rebrand(obj):
    if isinstance(obj, dict):
        return {k: _rebrand(v) for k, v in obj.items() if k != "details"}
    if isinstance(obj, str):
        return obj.replace("ZITADEL", BRAND).replace("Zitadel", BRAND)
    return obj


MESSAGES = {"init": "init", "passwordreset": "password_reset", "verifyemail": "verify_email", "password_change": "password_change",
            "passwordless_registration": "passwordless_registration", "verifyemailotp": "verify_email_otp",
            "invite_user": "invite_user", "domainclaimed": "domain_claimed"}


def texts():
    """Produktname statt ZITADEL in Anmeldemasken und System-Mails (de, en)."""
    for lang in LANGS:
        d = soft(f"login-text-{lang}", lambda lang=lang: call("GET", f"/admin/v1/text/default/login/{lang}"))
        if d and d.get("customText"):
            t = _rebrand(d["customText"])
            soft(f"set-login-text-{lang}", lambda t=t, lang=lang: call("PUT", f"/admin/v1/text/login/{lang}", t))
        for path, _ in MESSAGES.items():
            m = soft(f"msg-{path}-{lang}", lambda path=path, lang=lang: call("GET", f"/admin/v1/text/default/message/{path}/{lang}"))
            if m and m.get("customText"):
                t = _rebrand(m["customText"])
                t.pop("language", None)
                soft(f"set-msg-{path}-{lang}", lambda t=t, path=path, lang=lang: call("PUT", f"/admin/v1/text/message/{path}/{lang}", t))


def smtp():
    pw = os.environ.get("SMTP_PASS", "")
    sender = os.environ.get("SMTP_FROM", "noreply@system.ccmail.beryh.com")
    if not pw:
        WARN.append("SMTP_PASS fehlt – Zitadel kann noch keine Einrichtungs-/Rücksetz-Mails senden (INBETRIEBNAHME A0)")
        return "not_configured"
    found = call("POST", "/admin/v1/smtp/_search", {}).get("result") or []
    mine = [x for x in found if x.get("description") == "ryhcc-system"]
    cfg = {"senderAddress": sender, "senderName": BRAND, "tls": True, "host": "smtp.resend.com:2465", "user": "resend",
           "replyToAddress": "", "description": "ryhcc-system"}
    if mine:
        sid = mine[0]["id"]
        call("PUT", f"/admin/v1/smtp/{sid}", cfg)
        call("PUT", f"/admin/v1/smtp/{sid}/password", {"password": pw})
    else:
        sid = call("POST", "/admin/v1/smtp", {**cfg, "password": pw})["id"]
    soft("smtp-activate", lambda: call("POST", f"/admin/v1/smtp/{sid}/_activate", {}))
    return "configured"


# ---------------------------------------------------------------- Organisation, Projekt, App, Dienstkonto
def org_id() -> str:
    return call("GET", "/admin/v1/orgs/default")["org"]["id"]


def project(org: str) -> str:
    r = call("POST", "/management/v1/projects/_search", {"queries": [{"nameQuery": {"name": BRAND, "method": EQ}}]}, org=org)
    if r.get("result"):
        return r["result"][0]["id"]
    return call("POST", "/management/v1/projects", {"name": BRAND, "projectRoleAssertion": False, "projectRoleCheck": False,
                                                    "hasProjectCheck": False}, org=org)["id"]


def oidc_app(org: str, pid: str) -> dict:
    r = call("POST", f"/management/v1/projects/{pid}/apps/_search",
             {"queries": [{"nameQuery": {"name": "ryhcc-mail-web", "method": EQ}}]}, org=org)
    if r.get("result"):
        a = r["result"][0]
        return {"app_id": a["id"], "client_id": a.get("oidcConfig", {}).get("clientId"), "created": False}
    a = call("POST", f"/management/v1/projects/{pid}/apps/oidc", {
        "name": "ryhcc-mail-web", "redirectUris": [PUBLIC + "/auth/callback"], "postLogoutRedirectUris": [PUBLIC + "/"],
        "responseTypes": ["OIDC_RESPONSE_TYPE_CODE"], "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"],
        "appType": "OIDC_APP_TYPE_WEB", "authMethodType": "OIDC_AUTH_METHOD_TYPE_BASIC", "version": "OIDC_VERSION_1_0",
        "devMode": False, "accessTokenType": "OIDC_TOKEN_TYPE_BEARER", "idTokenUserinfoAssertion": True,
        "idTokenRoleAssertion": False, "accessTokenRoleAssertion": False, "skipNativeAppSuccessPage": True}, org=org)
    write_secret("oidc.json", json.dumps({"client_id": a["clientId"], "client_secret": a["clientSecret"]}))
    return {"app_id": a["appId"], "client_id": a["clientId"], "created": True}


def provisioner(org: str) -> dict:
    r = call("POST", "/management/v1/users/_search",
             {"queries": [{"userNameQuery": {"userName": "ccm-provisioner", "method": EQ}}]}, org=org)
    if r.get("result"):
        uid, created = r["result"][0]["id"], False
    else:
        uid = call("POST", "/management/v1/users/machine", {
            "userName": "ccm-provisioner", "name": "RyhCC Mail Einladungen",
            "description": "Legt Konten für Einladungen an (nur ORG_USER_MANAGER)",
            "accessTokenType": "ACCESS_TOKEN_TYPE_BEARER"}, org=org)["userId"]
        created = True
    call("POST", "/management/v1/orgs/me/members", {"userId": uid, "roles": ["ORG_USER_MANAGER"]}, org=org, ok409=True)
    # Neues Token nur, wenn das Konto neu ist oder .env noch keines hat (sonst würden Tokens bei jedem Lauf vermehrt)
    if created or os.environ.get("HAVE_PAT") != "1":
        pat = call("POST", f"/management/v1/users/{uid}/pats", {"expirationDate": "2027-12-31T00:00:00Z"}, org=org)
        write_secret("provisioner.pat", pat["token"])
    return {"user_id": uid, "created": created}


def configure():
    org = org_id()
    policies()
    branding()
    texts()
    mail = smtp()
    pid = project(org)
    app = oidc_app(org, pid)
    prov = provisioner(org)
    res = {"org_id": org, "project_id": pid, "app": app, "provisioner": prov, "smtp": mail,
           "issuer": f"https://{HOST}", "warnings": WARN}
    write_secret("result.json", json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))


def user(email: str, lang: str):
    org = org_id()
    email = email.strip().lower()
    r = call("POST", "/v2/users", {"queries": [{"emailQuery": {"emailAddress": email, "method": "TEXT_QUERY_METHOD_EQUALS_IGNORE_CASE"}}]})
    if r.get("result"):
        print(json.dumps({"user_id": r["result"][0]["userId"], "created": False}))
        return
    u = call("POST", "/management/v1/users/human/_import", {
        "userName": email, "profile": {"firstName": email.split("@")[0][:60], "lastName": "-", "displayName": email,
                                       "preferredLanguage": {"vi": "en"}.get(lang, lang)},
        "email": {"email": email, "isEmailVerified": False}, "passwordChangeRequired": False}, org=org)
    print(json.dumps({"user_id": u["userId"], "created": True}))


if __name__ == "__main__":
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "configure":
            configure()
        elif len(sys.argv) >= 3 and sys.argv[1] == "user":
            user(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] in ("de", "en", "vi") else "en")
        else:
            sys.exit(__doc__)
    except HTTPFail as e:
        sys.exit(f"FEHLER {e}")
