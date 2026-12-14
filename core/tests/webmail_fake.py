"""Attrappen für den Webmail-Strang (NIE echte Systeme): IMAP-Postfach im Speicher, Submission, ManageSieve.

FakeStore implementiert die Schnittstelle imapgw.MailStore und wertet die von imapgw.build_search erzeugten
SEARCH-Argumente selbst aus (quoted strings, LITERAL+, OR/NOT/HEADER/…) – damit wird auch geprüft, dass die erzeugten
Argumente syntaktisch sauber sind. Verhalten echter Server (Dovecot) kann abweichen; siehe docs/WEBMAIL.md.
"""
from __future__ import annotations

import email
import re
from datetime import date, datetime, timezone
from email import policy

from ccm import imapgw
from ccm.imapgw import GatewayError, MailStore

_MONTHS = {m: i + 1 for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"))}


def _arg(tok: bytes) -> str:
    if tok.startswith(b'"'):
        assert tok.endswith(b'"') and len(tok) >= 2, tok
        inner = tok[1:-1]
        assert not re.search(rb'(?<!\\)"', inner.replace(b"\\\\", b"")), "unescaped quote"
        return re.sub(rb"\\(.)", rb"\1", inner).decode("utf-8")
    if tok.startswith(b"{"):
        m = re.match(rb"^\{(\d+)\+\}\r\n", tok)
        assert m, tok
        body = tok[m.end():]
        assert len(body) == int(m.group(1))
        return body.decode("utf-8")
    assert b"\r" not in tok and b"\n" not in tok and b" " not in tok and b'"' not in tok, tok
    return tok.decode("ascii")


def _imap_date(s: str) -> date:
    d, m, y = s.split("-")
    return date(int(y), _MONTHS[m], int(d))


class Folder:
    def __init__(self, name: str, special: str | None, uidvalidity: int):
        self.name, self.special, self.uidvalidity = name, special, uidvalidity
        self.uidnext = 1
        self.msgs: dict[int, dict] = {}
        self.modseq = 1
        self.vanished: list[tuple[int, int]] = []


class FakeServer:
    def __init__(self):
        self.boxes: dict[str, dict[str, Folder]] = {}
        self.sent: list[tuple[str, list[str], bytes]] = []
        self.submit_error: GatewayError | None = None
        self.sieve: dict[str, dict[str, str]] = {}
        self.sieve_active: dict[str, str] = {}
        self.opened: list[str] = []
        self.capabilities = {"IMAP4REV1", "MOVE", "UIDPLUS", "CONDSTORE", "QRESYNC", "SORT", "SPECIAL-USE"}
        self._uv = 1000

    def box(self, address: str) -> dict[str, Folder]:
        if address not in self.boxes:
            self.boxes[address] = {}
            for n, sp in (("INBOX", "inbox"), ("Sent", "sent"), ("Drafts", "drafts"), ("Trash", "trash"), ("Junk", "junk")):
                self._mk(address, n, sp)
        return self.boxes[address]

    def _mk(self, address: str, name: str, special: str | None = None) -> Folder:
        self._uv += 1
        f = Folder(name, special, self._uv)
        self.boxes[address][name] = f
        return f

    def deliver(self, address: str, raw: bytes, folder: str = "INBOX", flags=(), when: datetime | None = None) -> int:
        f = self.box(address)[folder]
        uid = f.uidnext
        f.uidnext += 1
        f.modseq += 1
        f.msgs[uid] = {"raw": raw, "flags": set(flags), "date": when or datetime.now(timezone.utc), "modseq": f.modseq}
        return uid

    def store(self, address: str) -> "FakeStore":
        self.opened.append(address)
        return FakeStore(self, address)

    def submit(self, address: str, rcpts: list[str], raw: bytes):
        if self.submit_error:
            raise self.submit_error
        self.sent.append((address, list(rcpts), raw))

    def sieve_client(self, address: str) -> "FakeSieve":
        return FakeSieve(self, address)


class FakeSieve:
    def __init__(self, server: FakeServer, address: str):
        self.server, self.address = server, address

    def put_active(self, name: str, script: str):
        assert "\x00" not in script
        self.server.sieve.setdefault(self.address, {})[name] = script
        self.server.sieve_active[self.address] = name

    def close(self):
        pass


class FakeStore(MailStore):
    def __init__(self, server: FakeServer, address: str):
        self.server, self.address = server, address
        self.f = server.box(address)
        self.capabilities = set(server.capabilities)
        self.delimiter = "/"
        self.closed = False

    def close(self):
        self.closed = True

    def _folder(self, name: str) -> Folder:
        if name not in self.f:
            raise GatewayError("folder_not_found")
        return self.f[name]

    def list_folders(self) -> list[dict]:
        return [{"name": f.name, "delimiter": "/", "flags": set(), "special": f.special} for f in self.f.values()]

    def status(self, folder: str) -> dict:
        f = self._folder(folder)
        return {"messages": len(f.msgs), "unseen": sum(1 for m in f.msgs.values() if "\\Seen" not in m["flags"]),
                "uidnext": f.uidnext, "uidvalidity": f.uidvalidity, "highestmodseq": f.modseq}

    def create_folder(self, name: str):
        if name in self.f:
            raise GatewayError("folder_exists")
        self.server._mk(self.address, name, "snoozed" if name == imapgw.SNOOZED else None)

    def rename_folder(self, old: str, new: str):
        f = self._folder(old)
        if new in self.f:
            raise GatewayError("folder_exists")
        del self.f[old]
        f.name = new
        self.f[new] = f
        for n in [x for x in self.f if x.startswith(old + "/")]:
            sub = self.f.pop(n)
            sub.name = new + n[len(old):]
            self.f[sub.name] = sub

    def delete_folder(self, name: str):
        self._folder(name)
        del self.f[name]

    def folder_meta(self, folder: str) -> dict:
        f = self._folder(folder)
        return {"uidvalidity": f.uidvalidity, "highestmodseq": f.modseq, "exists": len(f.msgs)}

    # ---------------------------------------------------------------- Suche
    def _hdr(self, m: dict, name: str) -> str:
        msg = email.message_from_bytes(m["raw"], policy=policy.default)
        return " ".join(str(v) for v in (msg.get_all(name) or []))

    def _body(self, m: dict) -> str:
        msg = email.message_from_bytes(m["raw"], policy=policy.default)
        out = []
        for p in msg.walk():
            if p.get_content_maintype() == "text":
                try:
                    out.append(str(p.get_content()))
                except Exception:  # noqa: BLE001
                    pass
        return "\n".join(out)

    def _pred(self, toks: list[bytes], i: int):
        k = toks[i].decode("ascii").upper()
        i += 1
        if k == "ALL":
            return (lambda u, m: True), i
        if k in ("FROM", "TO", "CC", "BCC", "SUBJECT"):
            v = _arg(toks[i]).lower()
            return (lambda u, m, k=k, v=v: v in self._hdr(m, k).lower()), i + 1
        if k == "BODY":
            v = _arg(toks[i]).lower()
            return (lambda u, m, v=v: v in self._body(m).lower()), i + 1
        if k == "TEXT":
            v = _arg(toks[i]).lower()
            return (lambda u, m, v=v: v in m["raw"].decode("utf-8", "replace").lower() or v in self._body(m).lower()), i + 1
        if k == "HEADER":
            name, v = _arg(toks[i]), _arg(toks[i + 1]).lower()
            return (lambda u, m, n=name, v=v: v in self._hdr(m, n).lower()), i + 2
        if k in ("SINCE", "BEFORE"):
            d = _imap_date(_arg(toks[i]))
            if k == "SINCE":
                return (lambda u, m, d=d: m["date"].date() >= d), i + 1
            return (lambda u, m, d=d: m["date"].date() < d), i + 1
        flagmap = {"FLAGGED": ("\\Flagged", True), "UNFLAGGED": ("\\Flagged", False), "SEEN": ("\\Seen", True),
                   "UNSEEN": ("\\Seen", False), "ANSWERED": ("\\Answered", True), "UNANSWERED": ("\\Answered", False),
                   "DRAFT": ("\\Draft", True)}
        if k in flagmap:
            fl, want = flagmap[k]
            return (lambda u, m, fl=fl, want=want: (fl in m["flags"]) == want), i
        if k in ("KEYWORD", "UNKEYWORD"):
            kw = _arg(toks[i]).lower()
            want = k == "KEYWORD"
            return (lambda u, m, kw=kw, want=want: (kw in {x.lower() for x in m["flags"]}) == want), i + 1
        if k in ("LARGER", "SMALLER"):
            n = int(_arg(toks[i]))
            return ((lambda u, m, n=n: len(m["raw"]) > n) if k == "LARGER" else (lambda u, m, n=n: len(m["raw"]) < n)), i + 1
        if k == "UID":
            s = set(imapgw.parse_uid_set(_arg(toks[i])))
            return (lambda u, m, s=s: u in s), i + 1
        if k == "NOT":
            p, i = self._pred(toks, i)
            return (lambda u, m, p=p: not p(u, m)), i
        if k == "OR":
            a, i = self._pred(toks, i)
            b, i = self._pred(toks, i)
            return (lambda u, m, a=a, b=b: a(u, m) or b(u, m)), i
        raise AssertionError(f"unbekanntes Suchkriterium {k}")

    def _match(self, folder: str, criteria: list[bytes]) -> list[int]:
        f = self._folder(folder)
        toks = list(criteria)
        if toks and toks[0].upper() == b"CHARSET":
            toks = toks[2:]
        preds, i = [], 0
        while i < len(toks):
            p, i = self._pred(toks, i)
            preds.append(p)
        return sorted(u for u, m in f.msgs.items() if all(p(u, m) for p in preds))

    def search(self, folder: str, criteria: list[bytes], utf8: bool = False) -> list[int]:
        return self._match(folder, criteria)

    def sort(self, folder: str, keys: str, criteria: list[bytes], utf8: bool = False) -> list[int] | None:
        uids = self._match(folder, criteria)
        f = self._folder(folder)
        rev = keys.startswith("REVERSE ")
        key = keys.split()[-1]

        def k(u):
            m = f.msgs[u]
            if key == "DATE":
                return (m["date"], u)
            if key == "FROM":
                return (self._hdr(m, "from").lower(), u)
            if key == "SUBJECT":
                return (self._hdr(m, "subject").lower(), u)
            if key == "SIZE":
                return (len(m["raw"]), u)
            return (u,)
        return sorted(uids, key=k, reverse=rev)

    # ---------------------------------------------------------------- Lesen
    def fetch_headers(self, folder: str, uids: list[int]) -> list[dict]:
        f = self._folder(folder)
        out = []
        for u in uids:
            m = f.msgs.get(u)
            if not m:
                continue
            raw = m["raw"]
            head = raw.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in raw else raw.split(b"\n\n", 1)[0]
            out.append({"uid": u, "flags": set(m["flags"]), "size": len(raw), "internaldate": m["date"], "header": head + b"\r\n\r\n",
                        "modseq": m["modseq"]})
        return out

    def fetch_raw(self, folder: str, uid: int) -> bytes | None:
        m = self._folder(folder).msgs.get(uid)
        return m["raw"] if m else None

    # ---------------------------------------------------------------- Ändern
    def store_flags(self, folder: str, uids: list[int], add: bool, flags: list[str]):
        f = self._folder(folder)
        for u in uids:
            if u in f.msgs:
                f.modseq += 1
                m = f.msgs[u]
                m["flags"] = (m["flags"] | set(flags)) if add else {x for x in m["flags"] if x.lower() not in {y.lower() for y in flags}}
                m["modseq"] = f.modseq

    def copy(self, folder: str, uids: list[int], dest: str) -> dict[int, int]:
        f, d = self._folder(folder), self._folder(dest)
        out = {}
        for u in sorted(uids):
            if u in f.msgs:
                m = f.msgs[u]
                out[u] = self.server.deliver(self.address, m["raw"], dest, m["flags"], m["date"])
        return out

    def move(self, folder: str, uids: list[int], dest: str) -> dict[int, int]:
        out = self.copy(folder, uids, dest)
        self.expunge(folder, list(out))
        return out

    def expunge(self, folder: str, uids: list[int]):
        f = self._folder(folder)
        for u in uids:
            if f.msgs.pop(u, None) is not None:
                f.modseq += 1
                f.vanished.append((u, f.modseq))

    def append(self, folder: str, raw: bytes, flags: list[str]) -> int | None:
        self._folder(folder)
        return self.server.deliver(self.address, raw, folder, flags)

    def changes(self, folder: str, since_modseq: int) -> dict:
        f = self._folder(folder)
        return {"uidvalidity": f.uidvalidity, "highestmodseq": f.modseq, "exists": len(f.msgs),
                "changed": [{"uid": u, "flags": set(m["flags"]), "modseq": m["modseq"]} for u, m in sorted(f.msgs.items())
                            if m["modseq"] > since_modseq],
                "vanished": [u for u, ms in f.vanished if ms > since_modseq], "uids": sorted(f.msgs)}
