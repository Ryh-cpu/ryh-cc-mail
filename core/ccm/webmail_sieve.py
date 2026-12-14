"""Webmail: Filterregeln, Abwesenheit, Weiterleitung und Absenderlisten → Sieve (RFC 5228) und ManageSieve-Client (RFC 5804).

Erzeugung (compile_script) streng:
- jede Zeichenkette über q(): nur \\ und " werden escaped (RFC 5228 2.4.2), NUL und sonstige Steuerzeichen außer
  Zeilenumbruch/Tab werden entfernt; Kopfzeilen-Werte (Betreff, Ordner, Adressen) dürfen gar keine Zeilenumbrüche haben
  (Prüfung schon in der API; hier zusätzlich Ersetzung durch Leerzeichen).
- nur Vergleiche :is und :contains (keine Platzhalter-Auswertung durch :matches), Kopfzeilennamen nur [A-Za-z0-9-].
- Weiterleitung nur an geprüfte Adressen; externe Ziele nur, wenn die Organisation externe Weiterleitung erlaubt
  (ccm.mail_settings.external_forwarding) – sonst werden sie beim Übersetzen weggelassen. Keine Weiterleitung/Abwesenheit
  bei als Spam markierten Mails (X-Spam-Flag: YES aus Rspamd).
Reihenfolge im Skript: Sperrliste (→ Junk, stop) → Abwesenheit → Weiterleitung → Benutzerregeln.
ManageSieve: Anmeldung als `<postfach>*<master>` (SASL PLAIN) nach STARTTLS; ein Skript `ryhcc-webmail` wird hochgeladen und aktiv
gesetzt. NICHT gegen einen echten Server getestet (siehe docs/WEBMAIL.md).
"""
from __future__ import annotations

import base64
import os
import re
import socket
import ssl
from datetime import date, datetime, timezone
from typing import Callable

SCRIPT_NAME = "ryhcc-webmail"
CLIENT: Callable[[str], "SieveClient"] | None = None        # Tests: lambda address: FakeSieve(...)
_EMAIL = re.compile(r"^[a-z0-9._%+'-]{1,64}@([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}$")
_HDR = re.compile(r"^[A-Za-z0-9-]{1,60}$")
_KEYWORD = re.compile(r"^\$ccm_[a-z0-9]{8}$")
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
SPAM_TEST = 'header :contains "X-Spam-Flag" "YES"'


class SieveError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def configured(env=os.environ) -> bool:
    return bool((env.get("CCM_SIEVE_HOST") or env.get("CCM_IMAP_HOST") or "").strip()
                and (env.get("CCM_IMAP_MASTER_USER") or "").strip() and (env.get("CCM_IMAP_MASTER_PASS") or "").strip())


def available() -> bool:
    return CLIENT is not None or configured()


# =====================================================================================================
# Erzeugung
# =====================================================================================================
def q(s: str, multiline: bool = False) -> str:
    s = _BAD.sub("", str(s))
    if not multiline:
        s = s.replace("\r", " ").replace("\n", " ")
    else:
        s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def qlist(items) -> str:
    return "[" + ", ".join(q(i) for i in items) + "]"


def _addr_tests(items: list[str]) -> list[str]:
    """Adressen und Domains (@beispiel.de) einer Liste als Sieve-Tests auf den Absender."""
    emails = [i for i in items if _EMAIL.match(i)]
    doms = [i[1:] for i in items if i.startswith("@") and _DOMAIN.match(i[1:])]
    out = []
    if emails:
        out.append(f'address :all :is "from" {qlist(emails)}')
    if doms:
        out.append(f'address :domain :is "from" {qlist(doms)}')
    return out


def _anyof(tests: list[str]) -> str:
    return tests[0] if len(tests) == 1 else "anyof(" + ", ".join(tests) + ")"


def _cond(c: dict) -> tuple[str, set[str]]:
    field, op, val = c["field"], c["op"], c["value"]
    neg = op.startswith("not_")
    kind = ":is" if op.endswith("is") else ":contains"
    req: set[str] = set()
    if field in ("from", "to", "cc"):
        names = {"from": '"from"', "to": '"to"', "cc": '"cc"'}[field]
        t = f"address :all {kind} {names} {q(val)}" if kind == ":is" else f"header {kind} {names} {q(val)}"
    elif field == "recipient":
        t = f'header {kind} ["to", "cc"] {q(val)}'
    elif field == "subject":
        t = f'header {kind} "subject" {q(val)}'
    elif field == "header":
        if not _HDR.match(c.get("header") or ""):
            raise SieveError("invalid_header")
        t = f"header {kind} {q(c['header'])} {q(val)}"
    elif field == "body":
        req.add("body")
        t = f"body :text {kind} {q(val)}"
    else:
        raise SieveError("invalid_field")
    return (f"not {t}" if neg else t), req


def _actions(acts: list[dict], tags: dict[str, str], allow_external: Callable[[str], bool]) -> tuple[list[str], set[str]]:
    lines, req = [], set()
    order = {"mark_read": 0, "flag": 0, "tag": 0, "forward": 1, "move": 2, "discard": 3, "stop": 4}
    for a in sorted(acts, key=lambda x: order.get(x.get("type"), 9)):
        t = a.get("type")
        if t == "mark_read":
            req.add("imap4flags")
            lines.append('addflag "\\\\Seen";')
        elif t == "flag":
            req.add("imap4flags")
            lines.append('addflag "\\\\Flagged";')
        elif t == "tag":
            kw = tags.get(str(a.get("tag_id")))
            if kw and _KEYWORD.match(kw):
                req.add("imap4flags")
                lines.append(f"addflag {q(kw)};")
        elif t == "forward":
            to = str(a.get("to") or "").lower()
            if _EMAIL.match(to) and allow_external(to):
                if a.get("keep", True):
                    req.add("copy")
                    lines.append(f"redirect :copy {q(to)};")
                else:
                    lines.append(f"redirect {q(to)};")
        elif t == "move":
            req |= {"fileinto", "mailbox"}
            lines.append(f"fileinto :create {q(a['folder'])};")
        elif t == "discard":
            lines.append("discard;")
        elif t == "stop":
            lines.append("stop;")
    # Hinweis: redirect ohne :copy hebt das implizite Behalten auf (gewollt: „nicht behalten“)
    return lines, req


def _tz_offset(tz: str | None, on: date) -> str:
    try:
        from zoneinfo import ZoneInfo
        off = datetime(on.year, on.month, on.day, 12, tzinfo=ZoneInfo(tz or "UTC")).utcoffset()
    except Exception:  # noqa: BLE001
        off = None
    mins = int(off.total_seconds() // 60) if off else 0
    sign = "+" if mins >= 0 else "-"
    mins = abs(mins)
    return f"{sign}{mins // 60:02d}{mins % 60:02d}"


def compile_script(src: dict) -> str:
    """src: {rules, vacation, forwarding, senders, tags {tag_id: keyword}, external_forwarding, org_domains, own_addresses,
    timezone, version}. Liefert das vollständige Sieve-Skript (CRLF)."""
    org_domains = {d.lower() for d in src.get("org_domains") or []}
    ext_ok = bool(src.get("external_forwarding"))

    def allow_external(addr: str) -> bool:
        return ext_ok or addr.split("@", 1)[1] in org_domains

    body: list[str] = []
    req: set[str] = set()
    tags = {str(k): v for k, v in (src.get("tags") or {}).items()}

    # 1. Sperrliste (Erlaubtliste hat Vorrang)
    snd = src.get("senders") or {}
    block, allow = _addr_tests(list(snd.get("block") or [])), _addr_tests(list(snd.get("allow") or []))
    if block:
        req |= {"fileinto", "mailbox"}
        cond = _anyof(block)
        if allow:
            cond = f"allof({cond}, not {_anyof(allow)})"
        body += ["# Sperrliste", f"if {cond} {{", '  fileinto :create "Junk";', "  stop;", "}"]

    # 2. Abwesenheit
    vac = src.get("vacation") or {}
    if vac.get("enabled"):
        req.add("vacation")
        tests = [f"not {SPAM_TEST}", 'not exists "list-id"', 'not header :contains "precedence" ["bulk", "list", "junk"]']
        for key, op in (("starts", "ge"), ("ends", "le")):
            if vac.get(key):
                d = date.fromisoformat(str(vac[key]))
                req |= {"date", "relational"}
                tests.append(f'currentdate :zone {q(_tz_offset(src.get("timezone"), d))} :value {q(op)} "date" {q(d.isoformat())}')
        if vac.get("internal_only") and org_domains:
            tests.append(f'address :domain :is "from" {qlist(sorted(org_domains))}')
        days = max(1, min(int(vac.get("days") or 7), 30))
        own = [a for a in (src.get("own_addresses") or []) if _EMAIL.match(a)]
        args = f":days {days} :subject {q(vac.get('subject') or '')}"
        if own:
            args += f" :addresses {qlist(own)}"
        body += ["# Abwesenheit", f"if allof({', '.join(tests)}) {{",
                 f"  vacation {args} {q(vac.get('message') or '', multiline=True)};", "}"]

    # 3. Weiterleitung (nicht für Spam)
    fwd = src.get("forwarding") or {}
    if fwd.get("enabled"):
        # nur bestätigte Ziele (Bestätigungsmail an das Ziel, siehe docs/WEBMAIL.md); interne Ziele gelten als bestätigt
        t = str(fwd.get("target") or "").lower()
        targets = [t] if fwd.get("target_status") == "confirmed" and _EMAIL.match(t) and allow_external(t) else []
        if targets:
            keep = bool(fwd.get("keep_copy", True))
            if keep:
                req.add("copy")
            body += ["# Weiterleitung", f"if not {SPAM_TEST} {{"]
            body += [f"  redirect{' :copy' if keep else ''} {q(t)};" for t in targets]
            body.append("}")

    # 4. Benutzerregeln
    for r in src.get("rules") or []:
        if not r.get("enabled", True):
            continue
        tests = []
        for c in r.get("conditions") or []:
            t, rq = _cond(c)
            tests.append(t)
            req |= rq
        acts, rq = _actions(r.get("actions") or [], tags, allow_external)
        req |= rq
        if not tests or not acts:
            continue
        join = "allof" if r.get("match", "all") == "all" else "anyof"
        cond = tests[0] if len(tests) == 1 else f"{join}({', '.join(tests)})"
        body.append(f"# Regel {q(r.get('name') or '')}")
        body.append(f"if {cond} {{")
        body += [f"  {a}" for a in acts]
        body.append("}")

    order = ["body", "copy", "date", "fileinto", "imap4flags", "mailbox", "relational", "vacation"]
    head = [f"# RyhCC Mail – automatisch erzeugt, nicht von Hand ändern (Version {int(src.get('version') or 0)})"]
    used = [r for r in order if r in req]
    if used:
        head.append(f"require {qlist(used)};")
    return "\r\n".join(head + body) + "\r\n"


# =====================================================================================================
# ManageSieve (RFC 5804), minimal: STARTTLS, AUTHENTICATE PLAIN, PUTSCRIPT, SETACTIVE, GETSCRIPT, LOGOUT
# =====================================================================================================
class SieveClient:
    def put_active(self, name: str, script: str): raise NotImplementedError
    def close(self): ...


class ManageSieve(SieveClient):
    def __init__(self, address: str, env=os.environ):
        from .imapgw import _tls_context, master_login
        host = (env.get("CCM_SIEVE_HOST") or env["CCM_IMAP_HOST"]).strip()
        port = int(env.get("CCM_SIEVE_PORT", "4190"))
        try:
            self.sock = socket.create_connection((host, port), timeout=float(env.get("CCM_IMAP_TIMEOUT", "20")))
            self.f = self.sock.makefile("rb")
            self._response()
            self._cmd(b"STARTTLS")
            self.sock = _tls_context(env).wrap_socket(self.sock, server_hostname=host)
            self.f = self.sock.makefile("rb")
            self._response()                                # Fähigkeiten nach STARTTLS
            cred = base64.b64encode(b"\0" + master_login(address, env).encode() + b"\0" + env["CCM_IMAP_MASTER_PASS"].encode())
            ok = self._cmd(b'AUTHENTICATE "PLAIN" "' + cred + b'"', raise_on_no=False)
            if not ok:
                raise SieveError("auth_failed")
        except SieveError:
            self.close()
            raise
        except (OSError, ssl.SSLError):
            self.close()
            raise SieveError("unreachable") from None

    def _line(self) -> bytes:
        line = self.f.readline(65536)
        if not line:
            raise SieveError("connection_lost")
        return line.rstrip(b"\r\n")

    def _response(self) -> tuple[bool, list[bytes]]:
        data = []
        while True:
            line = self._line()
            m = re.search(rb"\{(\d+)\+?\}$", line)
            if m:                                           # Literal in der Antwort
                n = int(m.group(1))
                if n > 1_000_000:
                    raise SieveError("response_too_large")
                data.append(self.f.read(n))
                continue
            up = line[:3].upper()
            if up.startswith(b"OK"):
                return True, data
            if up.startswith(b"NO") or up.startswith(b"BYE"):
                return False, data
            data.append(line)

    def _cmd(self, line: bytes, raise_on_no: bool = True) -> bool:
        self.sock.sendall(line + b"\r\n")
        ok, _ = self._response()
        if not ok and raise_on_no:
            raise SieveError("sieve_rejected")
        return ok

    @staticmethod
    def _lit(s: bytes) -> bytes:
        return b"{%d+}\r\n" % len(s) + s

    def put_active(self, name: str, script: str):
        data = script.encode("utf-8")
        n = b'"' + name.encode() + b'"'
        self._cmd(b"PUTSCRIPT " + n + b" " + self._lit(data))
        self._cmd(b"SETACTIVE " + n)

    def close(self):
        try:
            self.sock.sendall(b"LOGOUT\r\n")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


def open_client(address: str) -> SieveClient:
    if CLIENT is not None:
        return CLIENT(address)
    if not configured():
        raise SieveError("not_configured")
    return ManageSieve(address)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
