"""Client für die Mailcow-REST-API (Business-Mail-Server, siehe docs/MAILSERVER.md).

- Erreichbar nur über das private Netz (Tailscale/WireGuard): MAILCOW_API_URL z. B. http://mail-01.tailnet:8080
- Schlüssel: MAILCOW_API_KEY (Lese-/Schreibschlüssel aus der Mailcow-Oberfläche, nur in /opt/ryh-ccmail/.env)
- Keine Geheimnisse, Adressen oder Antworttexte in Fehlern/Logs: MailcowError trägt nur einen kurzen Code.
- Ist MAILCOW_API_URL oder MAILCOW_API_KEY leer, gilt die Infrastruktur als nicht vorhanden (configured() = False).

Angenommene Endpunkte (Mailcow API v1, https://docs.mailcow.email/third_party/mailcow-api/ und
https://demo.mailcow.email/api/ – GEGEN DIE FEST GEPINNTE VERSION PRÜFEN, bevor etwas live geht):
  GET  /api/v1/get/domain/{domain}            POST /api/v1/add/domain       POST /api/v1/edit/domain     POST /api/v1/delete/domain
  GET  /api/v1/get/dkim/{domain}              POST /api/v1/add/dkim         POST /api/v1/delete/dkim
  GET  /api/v1/get/mailbox/{address|all}      POST /api/v1/add/mailbox      POST /api/v1/edit/mailbox    POST /api/v1/delete/mailbox
  GET  /api/v1/get/alias/{id|all}             POST /api/v1/add/alias        POST /api/v1/edit/alias      POST /api/v1/delete/alias
  GET  /api/v1/get/app-passwd/all/{mailbox}   POST /api/v1/add/app-passwd   POST /api/v1/delete/app-passwd
Antwort schreibender Aufrufe: Liste von {"type": "success"|"danger"|"error", "log": [...], "msg": [...]}.
Kontingente in Mailcow in MiB.
"""
from __future__ import annotations

import os
import re
import secrets
from typing import Any

import httpx

TRANSPORT: httpx.BaseTransport | None = None      # Tests: httpx.MockTransport (nie echte Systeme)
_CODE = re.compile(r"[^a-z0-9_]")
MIB = 1048576
APP_PROTOCOLS = {"imap": "imap_access", "smtp": "smtp_access", "dav": "dav_access"}


class MailcowError(Exception):
    """code: kurzer, ungefährlicher Fehlercode (z. B. timeout, unreachable, auth_failed, http_500, domain_exists)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def configured(env=os.environ) -> bool:
    return bool((env.get("MAILCOW_API_URL") or "").strip() and (env.get("MAILCOW_API_KEY") or "").strip())


def _code(v: Any) -> str:
    """Erster Meldungsteil als Code; abgeschnitten vor dem ersten Sonderzeichen (keine Adressen/Werte in Logs)."""
    if isinstance(v, list):
        v = v[0] if v else ""
    head = re.match(r"[A-Za-z0-9_ -]*", str(v or "")).group(0)
    return (_CODE.sub("", re.sub(r"[ -]+", "_", head.strip().lower()))[:60]).strip("_") or "error"


class Mailcow:
    def __init__(self, url: str, key: str, transport: httpx.BaseTransport | None = None, timeout: float = 15.0):
        if not url or not key:
            raise MailcowError("not_configured")
        self.c = httpx.Client(base_url=url.rstrip("/") + "/api/v1",
                              headers={"X-API-Key": key, "Accept": "application/json", "Content-Type": "application/json"},
                              timeout=httpx.Timeout(timeout, connect=5.0), transport=transport or TRANSPORT,
                              follow_redirects=False, verify=os.environ.get("MAILCOW_TLS_VERIFY", "1") != "0")

    @classmethod
    def from_env(cls, env=os.environ) -> "Mailcow":
        if not configured(env):
            raise MailcowError("not_configured")
        return cls(env["MAILCOW_API_URL"].strip(), env["MAILCOW_API_KEY"].strip())

    def close(self):
        self.c.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # ------------------------------------------------------------------ Transport
    def _req(self, method: str, path: str, payload: Any = None) -> Any:
        try:
            r = self.c.request(method, path, json=payload) if payload is not None else self.c.request(method, path)
        except httpx.TimeoutException:
            raise MailcowError("timeout") from None
        except httpx.HTTPError:
            raise MailcowError("unreachable") from None
        if r.status_code in (401, 403):
            raise MailcowError("auth_failed")
        if r.status_code >= 400:
            raise MailcowError(f"http_{r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise MailcowError("bad_response") from None

    def _get(self, path: str) -> Any:
        return self._req("GET", path)

    def _post(self, path: str, payload: Any) -> list:
        res = self._req("POST", path, payload)
        items = res if isinstance(res, list) else [res]
        for it in items:
            if isinstance(it, dict) and it.get("type") in ("danger", "error"):
                raise MailcowError(_code(it.get("msg")))
        return items

    @staticmethod
    def _obj(v: Any) -> dict | None:
        """Mailcow liefert für Unbekanntes {} oder []; ein Treffer ist ein nicht leeres Objekt (oder Liste mit einem)."""
        if isinstance(v, list):
            v = v[0] if len(v) == 1 else None
        return v if isinstance(v, dict) and v else None

    # ------------------------------------------------------------------ Domains
    def get_domain(self, domain: str) -> dict | None:
        return self._obj(self._get(f"/get/domain/{domain}"))

    def ensure_domain(self, domain: str, active: bool, storage_bytes: int | None, max_mailbox_bytes: int | None = None,
                      mailboxes: int = 1000, aliases: int = 2000):
        quota = max(int((storage_bytes or 0) // MIB), 0)          # 0 = in Mailcow unbegrenzt; Grenze setzt RyhCC Mail
        attr = {"active": "1" if active else "0", "quota": quota, "maxquota": int((max_mailbox_bytes or storage_bytes or 0) // MIB),
                "defquota": min(1024, quota) if quota else 1024, "mailboxes": mailboxes, "aliases": aliases}
        if self.get_domain(domain):
            self._post("/edit/domain", {"items": [domain], "attr": attr})
        else:
            self._post("/add/domain", {"domain": domain, "description": "ryhcc-mail", "backupmx": "0",
                                       "relay_all_recipients": "0", "restart_sogo": "0", **attr})

    def dkim(self, domain: str, selector: str, key_size: int = 2048) -> str:
        """Öffentlichen DKIM-Eintrag liefern; legt den Schlüssel an, falls es keinen gibt."""
        cur = self._obj(self._get(f"/get/dkim/{domain}"))
        if not cur or not cur.get("dkim_txt"):
            self._post("/add/dkim", {"domains": domain, "dkim_selector": selector, "key_size": key_size})
            cur = self._obj(self._get(f"/get/dkim/{domain}"))
        if not cur or not cur.get("dkim_txt"):
            raise MailcowError("dkim_unavailable")
        return str(cur["dkim_txt"])

    def delete_domain(self, domain: str):
        if self.get_domain(domain):
            self._post("/delete/dkim", [domain])
            self._post("/delete/domain", [domain])

    # ------------------------------------------------------------------ Postfächer
    def get_mailbox(self, address: str) -> dict | None:
        return self._obj(self._get(f"/get/mailbox/{address}"))

    def ensure_mailbox(self, local_part: str, domain: str, name: str, quota_bytes: int, active: bool, sender_acl: list[str]):
        address = f"{local_part}@{domain}"
        attr = {"name": name, "quota": int(quota_bytes // MIB), "active": "1" if active else "0",
                "sender_acl": ["default", *sender_acl]}
        if not self.get_mailbox(address):
            # Zufallspasswort, nie gespeichert und nie angezeigt: Zugriff nur über App-Passwörter bzw. RyhCC Mail
            pw = secrets.token_urlsafe(48)
            self._post("/add/mailbox", {"local_part": local_part, "domain": domain, "name": name, "quota": attr["quota"],
                                        "password": pw, "password2": pw, "active": attr["active"], "force_pw_update": "0",
                                        "tls_enforce_in": "1", "tls_enforce_out": "1"})
        self._post("/edit/mailbox", {"items": [address], "attr": attr})

    def delete_mailbox(self, address: str):
        if self.get_mailbox(address):
            self._post("/delete/mailbox", [address])

    def mailbox_usage(self) -> list[dict]:
        """[{"address", "used_bytes"}] für alle Postfächer (Feld quota_used in Bytes – gegen gepinnte Version prüfen)."""
        res = self._get("/get/mailbox/all")
        out = []
        for m in res if isinstance(res, list) else []:
            if isinstance(m, dict) and m.get("username") is not None and m.get("quota_used") is not None:
                try:
                    out.append({"address": str(m["username"]).lower(), "used_bytes": int(m["quota_used"])})
                except (TypeError, ValueError):
                    continue
        return out

    # ------------------------------------------------------------------ Aliasse (auch Verteiler und Weiterleitungen)
    def find_alias(self, address: str, alias_id: int | None = None) -> dict | None:
        if alias_id:
            a = self._obj(self._get(f"/get/alias/{int(alias_id)}"))
            if a and str(a.get("address", "")).lower() == address:
                return a
        res = self._get("/get/alias/all")
        for a in res if isinstance(res, list) else []:
            if isinstance(a, dict) and str(a.get("address", "")).lower() == address:
                return a
        return None

    def ensure_alias(self, address: str, goto: list[str], active: bool, alias_id: int | None = None) -> int:
        cur = self.find_alias(address, alias_id)
        attr = {"address": address, "goto": ",".join(goto), "active": "1" if active else "0", "sogo_visible": "0"}
        if cur:
            self._post("/edit/alias", {"items": [cur["id"]], "attr": attr})
            return int(cur["id"])
        self._post("/add/alias", attr)
        cur = self.find_alias(address)
        if not cur:
            raise MailcowError("alias_not_found")
        return int(cur["id"])

    def delete_alias(self, address: str, alias_id: int | None = None):
        cur = self.find_alias(address, alias_id)
        if cur:
            self._post("/delete/alias", [cur["id"]])

    # ------------------------------------------------------------------ App-Passwörter
    def add_app_password(self, address: str, name: str, password: str, protocols: list[str]) -> int:
        self._post("/add/app-passwd", {"username": address, "app_name": name, "app_passwd": password, "app_passwd2": password,
                                       "active": "1", "protocols": [APP_PROTOCOLS[p] for p in protocols]})
        res = self._get(f"/get/app-passwd/all/{address}")
        for a in res if isinstance(res, list) else []:
            if isinstance(a, dict) and a.get("name") == name and a.get("id") is not None:
                return int(a["id"])
        raise MailcowError("app_password_not_found")

    def delete_app_password(self, mailcow_id: int):
        self._post("/delete/app-passwd", [int(mailcow_id)])
