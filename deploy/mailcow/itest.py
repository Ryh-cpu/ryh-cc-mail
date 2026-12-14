"""RyhCC Mail – Integrationstest gegen den ECHTEN Mailcow (nur Python-Standardbibliothek; Start über itest.sh).

Legt eine eigene Testdomain an (Beschreibung "ryhcc-itest", nie Kundendomains), zwei Postfächer und App-Passwörter, prüft
Submission 587/465, IMAP 993, DKIM-Signatur, Kontingent, Sieve-Abwesenheit über ManageSieve, Master-Benutzer, Widerruf von
App-Passwörtern, optional SPF/DKIM/DMARC bei einem externen Prüfpostfach, und räumt danach alles wieder ab.
Ausgabe je Prüfung PASS/FAIL/WARN/SKIP; Exit 1 bei mindestens einem FAIL. Gibt nie Passwörter oder Schlüssel aus.

Umgebung: ITEST_HOST, ITEST_NGINX_IP, ITEST_HTTPS_PORT, ITEST_API_KEY, ITEST_DOMAIN, optional ITEST_MASTER_USER,
ITEST_MASTER_PASS, ITEST_EXTERNAL_RCPT (z. B. check-auth@verifier.port25.com) + ITEST_EXTERNAL_DOMAIN (echte Domain mit DNS
in Mailcow, z. B. mail.<plattform-domain>), ITEST_SIEVE_HOST/PORT (127.0.0.1:4190), ITEST_WAIT (Sekunden, 90).
"""
from __future__ import annotations

import base64
import http.client
import imaplib
import json
import os
import re
import secrets
import smtplib
import socket
import ssl
import sys
import time
from email import message_from_bytes
from email.message import EmailMessage

HOST = os.environ["ITEST_HOST"]
NGINX_IP = os.environ["ITEST_NGINX_IP"]
HTTPS_PORT = int(os.environ.get("ITEST_HTTPS_PORT") or 443)
KEY = os.environ["ITEST_API_KEY"]
DOMAIN = os.environ["ITEST_DOMAIN"].lower()
WAIT = int(os.environ.get("ITEST_WAIT") or 90)
SIEVE = (os.environ.get("ITEST_SIEVE_HOST") or "127.0.0.1", int(os.environ.get("ITEST_SIEVE_PORT") or 4190))
TOK = secrets.token_hex(5)
CTX = ssl.create_default_context()
RESULTS: list[tuple[str, str, str]] = []


def rec(name: str, status: str, detail: str = "") -> None:
    RESULTS.append((name, status, detail))
    print(f"{status:<5} {name:<30} {detail}", flush=True)


def pw() -> str:
    """Zufälliges Passwort, das übliche Mailcow-Passwortregeln erfüllt (Groß/klein, Ziffer, Sonderzeichen)."""
    return secrets.token_urlsafe(24) + "Aa1!"


def err(e: Exception) -> str:
    """Fehler ohne Inhalte: nur Typ und ggf. SMTP-Code."""
    code = getattr(e, "smtp_code", None)
    return f"{type(e).__name__}{f' {code}' if code else ''}"


class ApiError(Exception):
    pass


class Api:
    def _conn(self) -> http.client.HTTPSConnection:
        raw = socket.create_connection((NGINX_IP, HTTPS_PORT), timeout=30)
        c = http.client.HTTPSConnection(HOST, HTTPS_PORT, timeout=30, context=CTX)
        c.sock = CTX.wrap_socket(raw, server_hostname=HOST)       # echtes Zertifikat für HOST, direkt an nginx
        return c

    def call(self, method: str, path: str, payload=None):
        c = self._conn()
        body = json.dumps(payload) if payload is not None else None
        headers = {"X-API-Key": KEY, "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            c.request(method, "/api/v1/" + path, body=body, headers=headers)
            r = c.getresponse()
            data = r.read()
        finally:
            c.close()
        if r.status >= 400:
            raise ApiError(f"http_{r.status}")
        return json.loads(data or b"null")

    def get(self, path: str):
        return self.call("GET", path)

    def post(self, path: str, payload):
        res = self.call("POST", path, payload)
        for it in res if isinstance(res, list) else [res]:
            if isinstance(it, dict) and it.get("type") in ("danger", "error"):
                msg = it.get("msg")
                msg = msg[0] if isinstance(msg, list) and msg else msg
                raise ApiError(re.sub(r"[^a-z0-9_]", "", str(msg).lower())[:60] or "error")
        return res


def found(v) -> bool:
    if isinstance(v, list):
        return len(v) > 0
    return isinstance(v, dict) and len(v) > 0


def msg(frm: str, to: str, subject: str, body: str = "RyhCC Mail Integrationstest") -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    m["Message-ID"] = f"<{secrets.token_hex(12)}@{DOMAIN}>"
    m.set_content(body)
    return m


def wait_for(user: str, password: str, subject: str, timeout: int = WAIT) -> bytes | None:
    """Wartet per IMAP 993 auf eine Nachricht mit diesem Betreff; liefert die Kopfzeilen."""
    end = time.time() + timeout
    while time.time() < end:
        with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
            im.login(user, password)
            im.select("INBOX", readonly=True)
            typ, data = im.search(None, "SUBJECT", f'"{subject}"')
            ids = data[0].split() if typ == "OK" and data and data[0] else []
            if ids:
                typ, got = im.fetch(ids[-1], "(BODY.PEEK[HEADER])")
                for part in got or []:
                    if isinstance(part, tuple):
                        return part[1]
        time.sleep(5)
    return None


def submit(port: int, user: str, password: str, m: EmailMessage) -> None:
    if port == 465:
        with smtplib.SMTP_SSL(HOST, 465, context=CTX, timeout=30) as s:
            s.login(user, password)
            s.send_message(m)
    else:
        with smtplib.SMTP(HOST, port, timeout=30) as s:
            s.starttls(context=CTX)
            s.login(user, password)
            s.send_message(m)


class ManageSieve:
    """Minimaler ManageSieve-Client (RFC 5804): STARTTLS, AUTHENTICATE PLAIN, PUTSCRIPT, SETACTIVE, DELETESCRIPT."""

    def __init__(self, host: str, port: int):
        self.s = socket.create_connection((host, port), timeout=20)
        self.f = self.s.makefile("rb")
        self._resp()

    def _resp(self) -> list[bytes]:
        lines = []
        while True:
            line = self.f.readline()
            if not line:
                raise OSError("sieve_closed")
            m = re.search(rb"\{(\d+)\+?\}\r\n$", line)
            if m:
                line += self.f.read(int(m.group(1)))
            lines.append(line)
            if re.match(rb"^(OK|NO|BYE)\b", line):
                if not line.startswith(b"OK"):
                    raise OSError("sieve_" + line.split()[0].decode().lower())
                return lines

    def cmd(self, text: bytes) -> list[bytes]:
        self.s.sendall(text + b"\r\n")
        return self._resp()

    def starttls(self) -> None:
        self.cmd(b"STARTTLS")
        self.s = CTX.wrap_socket(self.s, server_hostname=HOST)
        self.f = self.s.makefile("rb")
        self._resp()                       # Fähigkeiten nach TLS

    def login(self, user: str, password: str) -> None:
        tok = base64.b64encode(b"\0" + user.encode() + b"\0" + password.encode())
        self.cmd(b'AUTHENTICATE "PLAIN" "' + tok + b'"')

    def put(self, name: str, script: str) -> None:
        data = script.encode()
        self.cmd(f'PUTSCRIPT "{name}" {{{len(data)}+}}\r\n'.encode() + data)

    def close(self) -> None:
        try:
            self.cmd(b"LOGOUT")
        except OSError:
            pass
        self.s.close()


def main() -> int:
    api = Api()
    a, b = f"itest-a-{TOK}@{DOMAIN}", f"itest-b-{TOK}@{DOMAIN}"
    cred = {a: pw(), b: pw()}           # Postfach-Passwörter (nur für den Fallback bei ManageSieve)
    app = {a: pw(), b: pw()}            # App-Passwörter (normaler Zugang wie bei Kunden)
    created: dict[str, list] = {"domain": [], "mailbox": [], "app": []}
    try:
        # ------------------------------------------------------------ Vorbereitung
        try:
            ver = api.get("get/status/version")
            rec("api_reachable", "PASS", f"Mailcow {ver.get('version', '?') if isinstance(ver, dict) else '?'}")
        except (ApiError, OSError, ssl.SSLError) as e:
            rec("api_reachable", "FAIL", err(e))
            return 1
        cur = api.get(f"get/domain/{DOMAIN}")
        if found(cur):
            d = cur[0] if isinstance(cur, list) else cur
            if d.get("description") != "ryhcc-itest":
                rec("test_domain_free", "FAIL", "Domain existiert und gehört nicht dem Test – Abbruch")
                return 1
            cleanup_domain(api, DOMAIN)
        api.post("add/domain", {"domain": DOMAIN, "description": "ryhcc-itest", "aliases": 5, "mailboxes": 5, "defquota": 10,
                                "maxquota": 20, "quota": 100, "active": "1", "backupmx": "0", "relay_all_recipients": "0",
                                "restart_sogo": "0"})
        created["domain"].append(DOMAIN)
        api.post("add/dkim", {"domains": DOMAIN, "dkim_selector": "dkim", "key_size": 2048})
        dk = api.get(f"get/dkim/{DOMAIN}")
        rec("dkim_key_created", "PASS" if isinstance(dk, dict) and dk.get("dkim_txt") else "FAIL")
        for addr in (a, b):
            lp = addr.split("@")[0]
            api.post("add/mailbox", {"local_part": lp, "domain": DOMAIN, "name": "RyhCC Itest", "quota": 10,
                                     "password": cred[addr], "password2": cred[addr], "active": "1", "force_pw_update": "0",
                                     "tls_enforce_in": "1", "tls_enforce_out": "1"})
            created["mailbox"].append(addr)
        sieve_proto = True
        for addr in (a, b):
            base = {"username": addr, "app_name": f"ryhcc-itest-{TOK}", "app_passwd": app[addr], "app_passwd2": app[addr],
                    "active": "1"}
            try:
                api.post("add/app-passwd", {**base, "protocols": ["imap_access", "smtp_access", "sieve_access"]})
            except ApiError:
                sieve_proto = False
                api.post("add/app-passwd", {**base, "protocols": ["imap_access", "smtp_access"]})
        rec("app_passwords_created", "PASS", "mit sieve_access" if sieve_proto else "ohne sieve_access (Version kennt es nicht)")

        # ------------------------------------------------------------ SMTP
        try:
            with smtplib.SMTP(HOST, 25, timeout=30) as s:
                s.ehlo("itest.invalid")
                tls = s.has_extn("starttls")
                auth_plain = s.has_extn("auth")
                s.starttls(context=CTX)
                s.ehlo("itest.invalid")
                auth_tls = s.has_extn("auth")
            rec("smtp25_starttls", "PASS" if tls else "FAIL")
            rec("smtp25_no_auth", "PASS" if not (auth_plain or auth_tls) else "WARN", "AUTH auf Port 25 angeboten" if auth_plain or auth_tls else "")
        except (OSError, smtplib.SMTPException) as e:
            rec("smtp25_starttls", "FAIL", err(e))
        try:
            with smtplib.SMTP(HOST, 587, timeout=30) as s:
                s.starttls(context=CTX)
                s.send_message(msg(a, "postmaster@example.com", f"ryhcc-itest {TOK} relay"))
            rec("smtp587_requires_auth", "FAIL", "Versand ohne Anmeldung angenommen (offenes Relay!)")
        except smtplib.SMTPException as e:
            rec("smtp587_requires_auth", "PASS", err(e))
        try:
            submit(587, a, "falsch-" + pw(), msg(a, b, "x"))
            rec("smtp_wrong_password", "FAIL", "falsches Passwort angenommen")
        except smtplib.SMTPAuthenticationError:
            rec("smtp_wrong_password", "PASS")
        s587, s465 = f"ryhcc-itest {TOK} 587", f"ryhcc-itest {TOK} 465"
        for port, subj in ((587, s587), (465, s465)):
            try:
                submit(port, a, app[a], msg(a, b, subj))
                rec(f"submission_{port}_app_password", "PASS")
            except (OSError, smtplib.SMTPException) as e:
                rec(f"submission_{port}_app_password", "FAIL", err(e))

        # ------------------------------------------------------------ IMAP, DKIM, Kontingent
        hdr = wait_for(b, app[b], s587)
        rec("imap993_receive", "PASS" if hdr else "FAIL", "" if hdr else f"nicht in {WAIT}s angekommen")
        if hdr:
            m = message_from_bytes(hdr)
            sigs = " ".join(m.get_all("DKIM-Signature") or [])
            ok = re.search(rf"\bd={re.escape(DOMAIN)}\b", sigs) and re.search(r"\bs=dkim\b", sigs)
            rec("dkim_signature", "PASS" if ok else "FAIL", "" if ok else "keine DKIM-Signatur mit d=Testdomain, s=dkim")
        rec("imap993_receive_465", "PASS" if wait_for(b, app[b], s465, 30) else "FAIL")
        try:
            with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
                im.login(b, app[b])
                typ, data = im.getquotaroot("INBOX")
            txt = b" ".join(x for part in data for x in (part if isinstance(part, list) else [part]) if isinstance(x, bytes))
            mm = re.search(rb"STORAGE (\d+) (\d+)", txt)
            if mm and int(mm.group(2)) == 10 * 1024:
                rec("quota_reported", "PASS", f"{int(mm.group(1))} von {int(mm.group(2))} KiB")
            else:
                rec("quota_reported", "FAIL", "Kontingent 10 MiB nicht gemeldet")
        except (OSError, imaplib.IMAP4.error) as e:
            rec("quota_reported", "FAIL", err(e))
        try:
            with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
                im.login(b, "falsch-" + pw())
            rec("imap_wrong_password", "FAIL", "falsches Passwort angenommen")
        except imaplib.IMAP4.error:
            rec("imap_wrong_password", "PASS")

        # ------------------------------------------------------------ Sieve-Abwesenheit (ManageSieve)
        vac = f"ryhcc-itest-vacation {TOK}"
        ms = None
        try:
            ms = ManageSieve(*SIEVE)
            ms.starttls()
            used = "App-Passwort"
            try:
                ms.login(b, app[b])
            except OSError:
                ms.close()
                ms = ManageSieve(*SIEVE)
                ms.starttls()
                ms.login(b, cred[b])
                used = "Postfach-Passwort (App-Passwort ohne Sieve-Recht)"
            ms.put("ryhcc-itest", f'require ["vacation"];\nvacation :days 1 :subject "{vac}" "Abwesend (Test)";\n')
            ms.cmd(b'SETACTIVE "ryhcc-itest"')
            rec("managesieve_upload", "PASS", used)
            submit(587, a, app[a], msg(a, b, f"ryhcc-itest {TOK} an abwesend"))
            rec("sieve_vacation_reply", "PASS" if wait_for(a, app[a], vac) else "FAIL")
            ms.cmd(b'SETACTIVE ""')
            ms.cmd(b'DELETESCRIPT "ryhcc-itest"')
        except (OSError, ssl.SSLError, smtplib.SMTPException) as e:
            rec("managesieve_upload", "FAIL", err(e) + f" {e}" if str(e).startswith("sieve_") else err(e))
        finally:
            if ms:
                ms.close()

        # ------------------------------------------------------------ Master-Benutzer (Webmail-Gateway)
        mu, mp = os.environ.get("ITEST_MASTER_USER"), os.environ.get("ITEST_MASTER_PASS")
        if mu and mp:
            form = None
            for login in (f"{b}*{mu}", f"{b}*{mu}@mailcow.local"):
                try:
                    with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
                        im.login(login, mp)
                        im.select("INBOX", readonly=True)
                    form = login.replace(b, "<postfach>")
                    break
                except imaplib.IMAP4.error:
                    continue
            rec("imap_master_user", "PASS" if form else "FAIL", f"Anmeldeform {form}" if form else "keine der Formen angenommen")
        else:
            rec("imap_master_user", "SKIP", "DOVECOT_MASTER_USER/PASS nicht gesetzt")

        # ------------------------------------------------------------ App-Passwort widerrufen
        try:
            lst = api.get(f"get/app-passwd/all/{a}")
            ids = [x["id"] for x in lst if isinstance(x, dict) and x.get("name") == f"ryhcc-itest-{TOK}"] if isinstance(lst, list) else []
            api.post("delete/app-passwd", ids)
            time.sleep(3)
            try:
                with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
                    im.login(a, app[a])
                rec("app_password_revoked", "FAIL", "widerrufenes App-Passwort funktioniert noch")
            except imaplib.IMAP4.error:
                rec("app_password_revoked", "PASS")
        except (ApiError, KeyError) as e:
            rec("app_password_revoked", "FAIL", err(e))

        # ------------------------------------------------------------ extern: SPF/DKIM/DMARC (optional)
        ext, ext_dom = os.environ.get("ITEST_EXTERNAL_RCPT"), (os.environ.get("ITEST_EXTERNAL_DOMAIN") or "").lower()
        if ext and ext_dom:
            x = f"itest-x-{TOK}@{ext_dom}"
            xp, xa = pw(), pw()
            api.post("add/mailbox", {"local_part": x.split("@")[0], "domain": ext_dom, "name": "RyhCC Itest", "quota": 10,
                                     "password": xp, "password2": xp, "active": "1", "force_pw_update": "0"})
            created["mailbox"].append(x)
            api.post("add/app-passwd", {"username": x, "app_name": f"ryhcc-itest-{TOK}", "app_passwd": xa, "app_passwd2": xa,
                                        "active": "1", "protocols": ["imap_access", "smtp_access"]})
            submit(587, x, xa, msg(x, ext, f"ryhcc-itest {TOK} extern"))
            end, report = time.time() + 300, None
            while time.time() < end and report is None:
                time.sleep(15)
                with imaplib.IMAP4_SSL(HOST, 993, ssl_context=CTX, timeout=30) as im:
                    im.login(x, xa)
                    im.select("INBOX", readonly=True)
                    typ, data = im.search(None, "ALL")
                    for i in (data[0].split() if typ == "OK" and data and data[0] else []):
                        typ, got = im.fetch(i, "(BODY.PEEK[TEXT])")
                        body = b"".join(p[1] for p in got or [] if isinstance(p, tuple))
                        if b"SPF check" in body or b"DKIM check" in body:
                            report = body
            if report is None:
                rec("external_auth", "WARN", "keine Antwort des Prüfpostfachs in 300 s")
            else:
                for k in ("SPF", "DKIM", "DMARC"):
                    ok = re.search(rb"%s check:\s*pass" % k.encode(), report)
                    rec(f"external_{k.lower()}", "PASS" if ok else "FAIL")
        else:
            rec("external_auth", "SKIP", "ITEST_EXTERNAL_RCPT/ITEST_EXTERNAL_DOMAIN nicht gesetzt")
        return 0
    except (ApiError, OSError, smtplib.SMTPException, imaplib.IMAP4.error) as e:
        rec("unexpected", "FAIL", err(e) + (f" {e}" if isinstance(e, ApiError) else ""))
        return 1
    finally:
        try:
            for addr in created["mailbox"]:
                if not addr.endswith("@" + DOMAIN):          # Postfächer der Testdomain räumt cleanup_domain ab
                    api.post("delete/mailbox", [addr])
            for dom in created["domain"]:
                cleanup_domain(api, dom)
            rec("cleanup", "PASS")
        except (ApiError, OSError) as e:
            rec("cleanup", "FAIL", err(e) + " – Testdomain von Hand entfernen")


def cleanup_domain(api: Api, dom: str) -> None:
    boxes = api.get("get/mailbox/all")
    for m in boxes if isinstance(boxes, list) else []:
        if isinstance(m, dict) and str(m.get("domain", "")).lower() == dom:
            api.post("delete/mailbox", [m["username"]])
    try:
        api.post("delete/dkim", [dom])
    except ApiError:
        pass
    api.post("delete/domain", [dom])


if __name__ == "__main__":
    rc = main()
    fails = [n for n, s, _ in RESULTS if s == "FAIL"]
    print(f"== {'FAIL' if fails or rc else 'PASS'}: {sum(1 for r in RESULTS if r[1] == 'PASS')} PASS, {len(fails)} FAIL, "
          f"{sum(1 for r in RESULTS if r[1] == 'WARN')} WARN, {sum(1 for r in RESULTS if r[1] == 'SKIP')} SKIP")
    sys.exit(1 if fails or rc else 0)
