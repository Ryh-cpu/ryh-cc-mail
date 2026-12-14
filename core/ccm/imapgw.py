"""Webmail-Gateway: Zugriff auf die Business-Postfächer im Mailserver (Dovecot/Postfix aus Mailcow), siehe docs/WEBMAIL.md.

- IMAP (imaplib, TLS, nur über das private Netz) mit einem Dovecot-Master-Benutzer: Anmeldung als `<postfach>*<master>`.
  RyhCC Mail prüft VORHER die Rechte des Benutzers am Postfach (ccm.mailboxes/mailbox_members); der Master-Benutzer ist nur
  die technische Brücke. Zugangsdaten: CCM_IMAP_MASTER_USER / CCM_IMAP_MASTER_PASS – nie in Logs, Fehlern oder Antworten.
- Versand über Submission (smtplib, 587 + STARTTLS) als das Postfach mit denselben Master-Zugangsdaten (Dovecot-SASL in Postfix).
- Alles hinter der abstrakten Schnittstelle `MailStore`; Tests ersetzen FACTORY/SUBMITTER durch Attrappen im Speicher.
  Die echte Anbindung an Dovecot/Postfix ist NICHT gegen einen echten Server getestet (es gibt noch keinen).
- Suchanfragen werden aus geprüften Feldern gebaut (build_search): Zeichenketten immer als quoted string mit Escapes
  oder als LITERAL+ (Nicht-ASCII); CR/LF/NUL werden abgewiesen – keine Einschleusung in IMAP-Befehle möglich.
Fehler tragen nur kurze Codes (GatewayError.code), nie Server-Antworttexte oder Adressen.
"""
from __future__ import annotations

import base64
import imaplib
import os
import re
import smtplib
import socket
import ssl
from datetime import date, datetime
from typing import Any, Callable

for _c, _s in (("MOVE", ("SELECTED",)), ("ENABLE", ("AUTH",)), ("UNSELECT", ("SELECTED",))):
    imaplib.Commands.setdefault(_c, _s)

FACTORY: Callable[[str], "MailStore"] | None = None             # Tests: lambda address: FakeStore(...)
SUBMITTER: Callable[[str, list[str], bytes], None] | None = None  # Tests: Versand in eine Liste
MAX_RAW = 50 * 1024 * 1024
SPECIAL = ("inbox", "sent", "drafts", "trash", "junk", "archive", "snoozed")
SNOOZED = "Snoozed"
_FALLBACK_NAMES = {
    "sent": ("Sent", "Sent Messages", "Sent Items", "Gesendet", "Gesendete Objekte", "INBOX/Sent"),
    "drafts": ("Drafts", "Entwürfe", "INBOX/Drafts"),
    "trash": ("Trash", "Deleted Messages", "Deleted Items", "Papierkorb", "INBOX/Trash"),
    "junk": ("Junk", "Spam", "Junk E-mail", "INBOX/Junk"),
    "archive": ("Archive", "Archiv", "INBOX/Archive"),
    "snoozed": (SNOOZED,),
}
_DEFAULT_CREATE = {"sent": "Sent", "drafts": "Drafts", "trash": "Trash", "junk": "Junk", "archive": "Archive", "snoozed": SNOOZED}


class GatewayError(Exception):
    """code: kurzer Fehlercode (not_configured, unreachable, auth_failed, imap_error, folder_not_found, not_found, ...)."""

    def __init__(self, code: str, permanent: bool = True):
        super().__init__(code)
        self.code, self.permanent = code, permanent


# =====================================================================================================
# Konfiguration
# =====================================================================================================
def configured(env=os.environ) -> bool:
    return all((env.get(k) or "").strip() for k in ("CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER", "CCM_IMAP_MASTER_PASS"))


def available() -> bool:
    return FACTORY is not None or configured()


_ADDR = re.compile(r"^[a-z0-9._%+'-]{1,64}@[a-z0-9.-]{1,253}$")


def master_login(address: str, env=os.environ) -> str:
    """Dovecot-Master-Anmeldung `<postfach>*<master>` (auth_master_user_separator = * in Mailcow)."""
    a = (address or "").strip().lower()
    if not _ADDR.match(a) or "*" in a:
        raise GatewayError("invalid_address")
    return f"{a}*{env['CCM_IMAP_MASTER_USER'].strip()}"


def _tls_context(env=os.environ) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if env.get("CCM_IMAP_TLS_VERIFY", "1") == "0":      # nur bei internem Zertifikat; besser Tailscale-Zertifikat
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


# =====================================================================================================
# Ordnernamen (modified UTF-7, RFC 3501 5.1.3) und sichere Argumente
# =====================================================================================================
def mutf7_encode(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(b).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()
    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def mutf7_decode(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        ch = s[i]
        if ch == "&":
            j = s.find("-", i)
            if j < 0:
                raise GatewayError("bad_folder_name")
            if j == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1:j].replace(",", "/")
                b64 += "=" * (-len(b64) % 4)
                try:
                    out.append(base64.b64decode(b64).decode("utf-16-be"))
                except (ValueError, UnicodeDecodeError):
                    raise GatewayError("bad_folder_name") from None
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def imap_string(s: str | bytes) -> bytes:
    """Zeichenkette als IMAP-Argument: druckbares ASCII als quoted string (\\ und " escaped), sonst LITERAL+ ({n+}).
    CR, LF und NUL sind nie erlaubt (auch nicht im Literal) – damit kann kein Wert einen neuen Befehl beginnen."""
    b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    if b"\r" in b or b"\n" in b or b"\x00" in b:
        raise GatewayError("invalid_argument")
    if all(0x20 <= c <= 0x7E for c in b):
        return b'"' + b.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
    return b"{%d+}\r\n" % len(b) + b


def folder_arg(name: str) -> bytes:
    return imap_string(mutf7_encode(name))


def uid_set(uids) -> bytes:
    """Kompakte UID-Menge (1:5,7,9:10) nur aus positiven ganzen Zahlen."""
    vals = sorted({int(u) for u in uids})
    if not vals or vals[0] < 1 or vals[-1] > 4294967295:
        raise GatewayError("invalid_uid")
    parts, start, prev = [], vals[0], vals[0]
    for v in vals[1:]:
        if v == prev + 1:
            prev = v
            continue
        parts.append(f"{start}:{prev}" if start != prev else str(start))
        start = prev = v
    parts.append(f"{start}:{prev}" if start != prev else str(start))
    return ",".join(parts).encode()


def parse_uid_set(s: str) -> list[int]:
    out: list[int] = []
    for part in (s or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            a, b = part.split(":", 1)
            a, b = int(a), int(b)
            if a > b:
                a, b = b, a
            if b - a > 1_000_000:
                raise GatewayError("uid_range_too_large")
            out.extend(range(a, b + 1))
        else:
            out.append(int(part))
    return out


# =====================================================================================================
# Suche: geprüfte Kriterien → IMAP-SEARCH-Argumente
# =====================================================================================================
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
KEYWORD = re.compile(r"^\$?[A-Za-z0-9_]{1,40}$")
TEXT_FIELDS = ("from", "to", "cc", "bcc", "subject", "body", "text")
_HDR = re.compile(r"^[A-Za-z0-9-]{1,60}$")


def imap_date(d: date) -> bytes:
    return f"{d.day}-{_MONTHS[d.month - 1]}-{d.year:04d}".encode()


def build_search(c: dict) -> tuple[list[bytes], bool]:
    """c: geprüftes Wörterbuch (siehe r_webmail._search_input). -> (Argumente, charset_utf8)
    Alle Bedingungen werden UND-verknüpft; leere Suche = ALL."""
    out: list[bytes] = []
    utf8 = False
    for f in TEXT_FIELDS:
        v = c.get(f)
        if v is None:
            continue
        vals = v if isinstance(v, list) else [v]
        if len(vals) > 20:
            raise GatewayError("invalid_argument")
        for x in vals:
            if not isinstance(x, str) or not x.strip() or len(x) > 200 or _CTRL.search(x):
                raise GatewayError("invalid_argument")
            arg = imap_string(x.strip())
            utf8 = utf8 or arg.startswith(b"{")
            out += [f.upper().encode(), arg]
    for k, kw in (("since", b"SINCE"), ("before", b"BEFORE")):
        v = c.get(k)
        if v is not None:
            if not isinstance(v, date) or isinstance(v, datetime):
                raise GatewayError("invalid_argument")
            out += [kw, imap_date(v)]
    for k, yes, no in (("flagged", b"FLAGGED", b"UNFLAGGED"), ("unread", b"UNSEEN", b"SEEN"), ("answered", b"ANSWERED", b"UNANSWERED")):
        v = c.get(k)
        if v is True:
            out.append(yes)
        elif v is False:
            out.append(no)
    if c.get("has_attachment") is True:
        # IMAP kennt kein „hat Anhang“; Näherung über den Inhaltstyp (multipart/mixed), siehe docs/WEBMAIL.md
        out += [b"HEADER", b'"Content-Type"', b'"multipart/mixed"']
    for k, kw in (("keyword", b"KEYWORD"), ("not_keyword", b"UNKEYWORD")):
        v = c.get(k)
        for x in (v if isinstance(v, list) else [v] if v is not None else []):
            if not isinstance(x, str) or not KEYWORD.match(x):
                raise GatewayError("invalid_argument")
            out += [kw, x.encode()]
    for k, kw in (("larger", b"LARGER"), ("smaller", b"SMALLER")):
        v = c.get(k)
        if v is not None:
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 2_000_000_000:
                raise GatewayError("invalid_argument")
            out += [kw, str(v).encode()]
    hdr = c.get("header")
    if hdr is not None:
        name, val = hdr
        if not _HDR.match(name or "") or not isinstance(val, str) or len(val) > 500 or _CTRL.search(val):
            raise GatewayError("invalid_argument")
        a = imap_string(val)
        utf8 = utf8 or a.startswith(b"{")
        out += [b"HEADER", imap_string(name), a]
    if c.get("uids"):
        out += [b"UID", uid_set(c["uids"])]
    return (out or [b"ALL"]), utf8


# =====================================================================================================
# Schnittstelle
# =====================================================================================================
class MailStore:
    """Abstrakte Schnittstelle für ein Postfach. Ordner sind Unicode-Namen (z. B. 'INBOX', 'Projekte/Kunde Ä')."""

    capabilities: set[str] = set()
    delimiter: str = "/"

    def close(self): ...
    def list_folders(self) -> list[dict]: raise NotImplementedError          # [{name, delimiter, flags:set, special}]
    def status(self, folder: str) -> dict: raise NotImplementedError           # {messages, unseen, uidnext, uidvalidity, highestmodseq}
    def create_folder(self, name: str): raise NotImplementedError
    def rename_folder(self, old: str, new: str): raise NotImplementedError
    def delete_folder(self, name: str): raise NotImplementedError
    def search(self, folder: str, criteria: list[bytes], utf8: bool = False) -> list[int]: raise NotImplementedError
    def sort(self, folder: str, keys: str, criteria: list[bytes], utf8: bool = False) -> list[int] | None: return None
    def fetch_headers(self, folder: str, uids: list[int]) -> list[dict]: raise NotImplementedError
    # -> [{uid, flags:set, size, internaldate:datetime|None, header:bytes, modseq}]
    def fetch_raw(self, folder: str, uid: int) -> bytes | None: raise NotImplementedError
    def store_flags(self, folder: str, uids: list[int], add: bool, flags: list[str]): raise NotImplementedError
    def copy(self, folder: str, uids: list[int], dest: str) -> dict[int, int]: raise NotImplementedError
    def move(self, folder: str, uids: list[int], dest: str) -> dict[int, int]: raise NotImplementedError
    def expunge(self, folder: str, uids: list[int]): raise NotImplementedError
    def append(self, folder: str, raw: bytes, flags: list[str]) -> int | None: raise NotImplementedError
    def changes(self, folder: str, since_modseq: int) -> dict: raise NotImplementedError
    # -> {uidvalidity, highestmodseq, changed:[{uid, flags, modseq}], vanished:list[int]|None, uids:list[int]}
    def folder_meta(self, folder: str) -> dict: raise NotImplementedError       # {uidvalidity, highestmodseq, exists}

    # ---------------------------------------------------------------- gemeinsame Hilfen
    def special_folders(self) -> dict[str, str]:
        """Rolle → Ordnername (SPECIAL-USE, sonst übliche Namen)."""
        out: dict[str, str] = {}
        folders = self.list_folders()
        names = {f["name"] for f in folders}
        for f in folders:
            if f.get("special") and f["special"] not in out:
                out[f["special"]] = f["name"]
        for role, cands in _FALLBACK_NAMES.items():
            if role not in out:
                for n in cands:
                    if n in names:
                        out[role] = n
                        break
        out["inbox"] = "INBOX"
        return out

    def ensure_special(self, role: str) -> str:
        sp = self.special_folders()
        if role in sp:
            return sp[role]
        name = _DEFAULT_CREATE[role]
        self.create_folder(name)
        return name


SPECIAL_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk", "\\archive": "archive"}


# =====================================================================================================
# Echte Anbindung (Dovecot über IMAP). NICHT gegen einen echten Server getestet – siehe docs/WEBMAIL.md.
# =====================================================================================================
_LIST = re.compile(rb'^\((?P<flags>[^)]*)\) (?P<delim>"(?:[^"\\]|\\.)*"|NIL) (?P<name>.+)$')
_NUM = {k: re.compile(rb"\b" + k + rb" (\d+)") for k in (b"MESSAGES", b"UNSEEN", b"UIDNEXT", b"UIDVALIDITY", b"HIGHESTMODSEQ")}
_F_UID = re.compile(rb"\bUID (\d+)")
_F_FLAGS = re.compile(rb"\bFLAGS \(([^)]*)\)")
_F_SIZE = re.compile(rb"\bRFC822\.SIZE (\d+)")
_F_DATE = re.compile(rb'\bINTERNALDATE "([^"]+)"')
_F_MODSEQ = re.compile(rb"\bMODSEQ \((\d+)\)")
_COPYUID = re.compile(rb"COPYUID (\d+) ([0-9:,]+) ([0-9:,]+)")
_APPENDUID = re.compile(rb"APPENDUID (\d+) (\d+)")
HEADER_FIELDS = b"(FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES CONTENT-TYPE X-PRIORITY IMPORTANCE)"


def _unquote(b: bytes) -> str:
    b = b.strip()
    if b.startswith(b'"') and b.endswith(b'"'):
        b = re.sub(rb"\\(.)", rb"\1", b[1:-1])
    return b.decode("ascii", "replace")


def _copyuid_map(text: bytes) -> dict[int, int]:
    m = _COPYUID.search(text or b"")
    if not m:
        return {}
    src, dst = parse_uid_set(m.group(2).decode()), parse_uid_set(m.group(3).decode())
    return dict(zip(src, dst)) if len(src) == len(dst) else {}


class ImapStore(MailStore):
    def __init__(self, address: str, env=os.environ):
        if not configured(env):
            raise GatewayError("not_configured")
        host, port = env["CCM_IMAP_HOST"].strip(), int(env.get("CCM_IMAP_PORT", "993"))
        try:
            self.m = imaplib.IMAP4_SSL(host, port, ssl_context=_tls_context(env), timeout=float(env.get("CCM_IMAP_TIMEOUT", "20")))
        except (OSError, imaplib.IMAP4.error):
            raise GatewayError("unreachable", permanent=False) from None
        try:
            self.m.login(master_login(address, env), env["CCM_IMAP_MASTER_PASS"])
        except imaplib.IMAP4.error:
            self._quiet_close()
            raise GatewayError("auth_failed") from None
        self.capabilities = {str(c).upper() for c in self.m.capabilities}
        self._selected: tuple[str, bool] | None = None
        if "QRESYNC" in self.capabilities:
            try:
                self.m.enable("QRESYNC")
            except imaplib.IMAP4.error:
                pass
        elif "CONDSTORE" in self.capabilities:
            try:
                self.m.enable("CONDSTORE")
            except imaplib.IMAP4.error:
                pass

    # ---------------------------------------------------------------- Hilfen
    def _quiet_close(self):
        try:
            self.m.shutdown()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            self.m.logout()
        except Exception:  # noqa: BLE001
            self._quiet_close()

    def _ok(self, res) -> list:
        typ, data = res
        if typ != "OK":
            text = b" ".join(x for x in data if isinstance(x, bytes)).upper() if data else b""
            if b"NONEXISTENT" in text or b"DOESN'T EXIST" in text or b"NOT EXIST" in text:
                raise GatewayError("folder_not_found")
            if b"ALREADYEXISTS" in text or b"ALREADY EXISTS" in text:
                raise GatewayError("folder_exists")
            raise GatewayError("imap_error")
        return data

    def _run(self, fn, *a):
        try:
            return self._ok(fn(*a))
        except GatewayError:
            raise
        except imaplib.IMAP4.abort:
            raise GatewayError("connection_lost", permanent=False) from None
        except imaplib.IMAP4.error:
            raise GatewayError("imap_error") from None
        except (OSError, ssl.SSLError):
            raise GatewayError("unreachable", permanent=False) from None

    def _uid(self, cmd: str, *args) -> list:
        """UID-Befehl mit der getaggten Antwort (imaplib.uid() verwirft sie für COPY/STORE/EXPUNGE/MOVE)."""
        return self._run(self.m._simple_command, "UID", cmd, *args)

    def _select(self, folder: str, readonly: bool = True):
        if self._selected == (folder, readonly):
            return
        self._run(self.m.select, folder_arg(folder), readonly)
        self._selected = (folder, readonly)

    # ---------------------------------------------------------------- Ordner
    def list_folders(self) -> list[dict]:
        data = self._run(self.m.list, '""', '"*"')
        out = []
        it = iter(data)
        for row in it:
            if row is None:
                continue
            if isinstance(row, tuple):          # Name als Literal
                head, lit = row
                m = _LIST.match(head.rsplit(b" ", 1)[0] + b' ""')
                name_b = lit
            else:
                m = _LIST.match(row)
                name_b = m.group("name") if m else b""
                name_b = _unquote(name_b).encode() if name_b.startswith(b'"') else name_b
            if not m:
                continue
            flags = {f.lower() for f in m.group("flags").decode("ascii", "replace").split()}
            if "\\noselect" in flags or "\\nonexistent" in flags:
                continue
            delim = None if m.group("delim") == b"NIL" else _unquote(m.group("delim"))
            if delim:
                self.delimiter = delim
            name = mutf7_decode(name_b.decode("ascii", "replace"))
            special = next((SPECIAL_FLAGS[f] for f in flags if f in SPECIAL_FLAGS), None)
            if name.upper() == "INBOX":
                name, special = "INBOX", "inbox"
            out.append({"name": name, "delimiter": delim, "flags": flags, "special": special})
        return out

    def status(self, folder: str) -> dict:
        items = "(MESSAGES UNSEEN UIDNEXT UIDVALIDITY" + (" HIGHESTMODSEQ)" if "CONDSTORE" in self.capabilities
                                                          or "QRESYNC" in self.capabilities else ")")
        data = self._run(self.m.status, folder_arg(folder), items)
        raw = b" ".join(x if isinstance(x, bytes) else b" ".join(x) for x in data if x)
        out = {}
        for k, rx in _NUM.items():
            mm = rx.search(raw)
            out[k.decode().lower()] = int(mm.group(1)) if mm else None
        return out

    def create_folder(self, name: str):
        self._run(self.m.create, folder_arg(name))
        try:
            self.m.subscribe(folder_arg(name))
        except Exception:  # noqa: BLE001
            pass

    def rename_folder(self, old: str, new: str):
        self._selected = None
        self._run(self.m.rename, folder_arg(old), folder_arg(new))

    def delete_folder(self, name: str):
        if self._selected and self._selected[0] == name:
            self._run(self.m.close)
            self._selected = None
        self._run(self.m.delete, folder_arg(name))

    def folder_meta(self, folder: str) -> dict:
        self._selected = None
        self._select(folder, True)
        uv = self.m.response("UIDVALIDITY")[1]
        hm = self.m.response("HIGHESTMODSEQ")[1]
        ex = self.m.response("EXISTS")[1]
        return {"uidvalidity": int(uv[-1]) if uv and uv[-1] else None,
                "highestmodseq": int(hm[-1]) if hm and hm[-1] else None, "exists": int(ex[-1]) if ex and ex[-1] else 0}

    # ---------------------------------------------------------------- Suchen/Lesen
    def search(self, folder: str, criteria: list[bytes], utf8: bool = False) -> list[int]:
        self._select(folder, True)
        args = ([b"CHARSET", b"UTF-8"] if utf8 else []) + list(criteria)
        data = self._run(self.m.uid, "SEARCH", *args)
        txt = b" ".join(x for x in data if isinstance(x, bytes))
        txt = re.sub(rb"\(MODSEQ \d+\)", b"", txt)
        return [int(x) for x in txt.split() if x.isdigit()]

    def sort(self, folder: str, keys: str, criteria: list[bytes], utf8: bool = False) -> list[int] | None:
        if "SORT" not in self.capabilities:
            return None
        self._select(folder, True)
        data = self._run(self.m.uid, "SORT", f"({keys})", "UTF-8" if utf8 else "US-ASCII", *criteria)
        txt = b" ".join(x for x in data if isinstance(x, bytes))
        return [int(x) for x in txt.split() if x.isdigit()]

    def _fetch(self, folder: str, uids: list[int], items: bytes) -> list[tuple[bytes, bytes | None]]:
        self._select(folder, True)
        self.m.untagged_responses.pop("FETCH", None)
        data = self._run(self.m.uid, "FETCH", uid_set(uids), items)
        wanted = set(int(u) for u in uids)
        rows: list[tuple[bytes, bytes | None]] = []
        for x in data:
            if isinstance(x, tuple):
                rows.append((x[0], x[1]))
            elif isinstance(x, bytes) and x not in (b")",) and _F_UID.search(x):
                rows.append((x, None))
        best: dict[int, tuple[bytes, bytes | None]] = {}
        for head, lit in rows:
            u = int(_F_UID.search(head).group(1)) if _F_UID.search(head) else None
            if u in wanted and (u not in best or (best[u][1] is None and lit is not None)):
                best[u] = (head, lit)
        return list(best.values())

    def fetch_headers(self, folder: str, uids: list[int]) -> list[dict]:
        if not uids:
            return []
        items = b"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS " + HEADER_FIELDS + b"]"
        items += b" MODSEQ)" if ("CONDSTORE" in self.capabilities or "QRESYNC" in self.capabilities) else b")"
        out = []
        for head, lit in self._fetch(folder, uids, items):
            u = _F_UID.search(head)
            if not u:
                continue
            fl = _F_FLAGS.search(head)
            sz = _F_SIZE.search(head)
            dt = _F_DATE.search(head)
            ms = _F_MODSEQ.search(head)
            idate = None
            if dt:
                try:
                    idate = datetime.strptime(dt.group(1).decode(), "%d-%b-%Y %H:%M:%S %z")
                except ValueError:
                    idate = None
            out.append({"uid": int(u.group(1)), "flags": set(fl.group(1).decode("ascii", "replace").split()) if fl else set(),
                        "size": int(sz.group(1)) if sz else 0, "internaldate": idate, "header": lit or b"",
                        "modseq": int(ms.group(1)) if ms else None})
        return out

    def fetch_raw(self, folder: str, uid: int) -> bytes | None:
        for head, lit in self._fetch(folder, [uid], b"(UID RFC822.SIZE BODY.PEEK[])"):
            sz = _F_SIZE.search(head)
            if sz and int(sz.group(1)) > MAX_RAW:
                raise GatewayError("message_too_large")
            return lit
        return None

    # ---------------------------------------------------------------- Ändern
    def store_flags(self, folder: str, uids: list[int], add: bool, flags: list[str]):
        for f in flags:
            if not re.match(r"^\\?\$?[A-Za-z0-9_]{1,40}$", f):
                raise GatewayError("invalid_flag")
        self._select(folder, False)
        self._uid("STORE", uid_set(uids), "+FLAGS.SILENT" if add else "-FLAGS.SILENT", "(" + " ".join(flags) + ")")

    def copy(self, folder: str, uids: list[int], dest: str) -> dict[int, int]:
        self._select(folder, False)
        data = self._uid("COPY", uid_set(uids), folder_arg(dest))
        return _copyuid_map(b" ".join(x for x in data if isinstance(x, bytes)))

    def move(self, folder: str, uids: list[int], dest: str) -> dict[int, int]:
        self._select(folder, False)
        if "MOVE" in self.capabilities:
            self.m.untagged_responses.pop("COPYUID", None)
            self._uid("MOVE", uid_set(uids), folder_arg(dest))
            cu = self.m.response("COPYUID")[1]
            return _copyuid_map(b"COPYUID " + cu[-1]) if cu and cu[-1] else {}
        mapping = self.copy(folder, uids, dest)
        self.expunge(folder, uids)
        return mapping

    def expunge(self, folder: str, uids: list[int]):
        self._select(folder, False)
        self._uid("STORE", uid_set(uids), "+FLAGS.SILENT", r"(\Deleted)")
        if "UIDPLUS" in self.capabilities:
            self._uid("EXPUNGE", uid_set(uids))
        else:
            raise GatewayError("uidplus_required")

    def append(self, folder: str, raw: bytes, flags: list[str]) -> int | None:
        if len(raw) > MAX_RAW:
            raise GatewayError("message_too_large")
        self._selected = None
        data = self._run(self.m.append, folder_arg(folder), "(" + " ".join(flags) + ")", None, raw)
        m = _APPENDUID.search(b" ".join(x for x in data if isinstance(x, bytes)))
        return int(m.group(2)) if m else None

    def changes(self, folder: str, since_modseq: int) -> dict:
        meta = self.folder_meta(folder)
        uids = self.search(folder, [b"ALL"])
        if not ("CONDSTORE" in self.capabilities or "QRESYNC" in self.capabilities):
            return {**meta, "changed": None, "vanished": None, "uids": uids}
        changed = []
        if uids:
            qres = "QRESYNC" in self.capabilities
            mod = f"(CHANGEDSINCE {int(since_modseq)}{' VANISHED' if qres else ''})"
            self.m.untagged_responses.pop("VANISHED", None)
            data = self._run(self.m.uid, "FETCH", b"1:*", "(UID FLAGS)", mod)
            for x in data:
                head = x[0] if isinstance(x, tuple) else x
                if not isinstance(head, bytes):
                    continue
                u, fl, ms = _F_UID.search(head), _F_FLAGS.search(head), _F_MODSEQ.search(head)
                if u:
                    changed.append({"uid": int(u.group(1)), "flags": set(fl.group(1).decode().split()) if fl else set(),
                                    "modseq": int(ms.group(1)) if ms else None})
        vanished = None
        if "QRESYNC" in self.capabilities:
            vanished = []
            for v in self.m.response("VANISHED")[1] or []:
                if v:
                    vanished += parse_uid_set(v.decode().replace("(EARLIER)", "").strip())
        return {**meta, "changed": changed, "vanished": vanished, "uids": uids}


def open_store(address: str) -> MailStore:
    if FACTORY is not None:
        return FACTORY(address)
    if not configured():
        raise GatewayError("not_configured")
    return ImapStore(address)


# =====================================================================================================
# Versand (Submission 587 STARTTLS). NICHT gegen einen echten Server getestet.
# =====================================================================================================
def submit(address: str, rcpts: list[str], raw: bytes, env=os.environ):
    """Mail als `address` einliefern. Fehler: GatewayError(code, permanent) – 5xx dauerhaft, 4xx/Netz vorübergehend."""
    if SUBMITTER is not None:
        return SUBMITTER(address, rcpts, raw)
    if not configured(env):
        raise GatewayError("not_configured")
    host = (env.get("CCM_SMTP_HOST") or env["CCM_IMAP_HOST"]).strip()
    port = int(env.get("CCM_SMTP_PORT", "587"))
    try:
        with smtplib.SMTP(host, port, timeout=float(env.get("CCM_SMTP_TIMEOUT", "30"))) as s:
            s.ehlo()
            s.starttls(context=_tls_context(env))
            s.ehlo()
            s.login(master_login(address, env), env["CCM_IMAP_MASTER_PASS"])
            refused = s.sendmail(address, rcpts, raw)
            if refused and len(refused) == len(rcpts):
                raise GatewayError("all_recipients_refused")
    except GatewayError:
        raise
    except smtplib.SMTPAuthenticationError:
        raise GatewayError("auth_failed") from None
    except smtplib.SMTPRecipientsRefused:
        raise GatewayError("all_recipients_refused") from None
    except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as e:
        code = getattr(e, "smtp_code", 0) or 0
        raise GatewayError(f"smtp_{code}", permanent=500 <= code < 600) from None
    except smtplib.SMTPResponseException as e:
        code = e.smtp_code or 0
        raise GatewayError(f"smtp_{code}", permanent=500 <= code < 600) from None
    except (smtplib.SMTPException, OSError, socket.timeout, ssl.SSLError):
        raise GatewayError("smtp_unreachable", permanent=False) from None
