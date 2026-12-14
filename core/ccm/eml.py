"""EML-Export (RFC 5322 / MIME) mit der Standardbibliothek `email`.

- Kopfzeilen über `email.headerregistry` (Adressen) und `policy.SMTP` (CRLF, Faltung, RFC 2047 für Nicht-ASCII):
  Zeilenumbrüche in Werten werden vorher entfernt bzw. führen zum Auslassen des Werts – nie zu einer eingeschleusten Zeile.
- Aufbau: multipart/mixed( multipart/alternative(text/plain, text/html), Anhänge… ); ohne Anhänge nur multipart/alternative.
- Anhänge aus den gespeicherten Bytes; text/calendar behält Parameter wie method=REQUEST."""
from __future__ import annotations

import re
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime

from . import content as C

_CTL = re.compile(r"[\x00-\x1f\x7f]")
_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")
_TOKEN = re.compile(r"^[A-Za-z0-9!#$&^_.+-]{1,64}$")


def _clean(v: str | None, n: int = 250) -> str:
    return " ".join(_CTL.sub(" ", v or "").split())[:n]


def address(name: str | None, email: str | None) -> Address | None:
    e = (email or "").strip()
    if not C.valid_email(e):
        return None
    local, _, domain = e.rpartition("@")
    try:
        return Address(display_name=_clean(name, 120), username=local, domain=domain)
    except (ValueError, IndexError):
        return None


def _addrs(items) -> list[Address]:
    out = []
    for a in items or []:
        if isinstance(a, dict):
            x = address(a.get("name"), a.get("email"))
        else:
            x = address(None, str(a))
        if x is not None:
            out.append(x)
    return out


def _ctype(ct: str) -> tuple[str, str, dict]:
    parts = [p.strip() for p in (ct or "").split(";") if p.strip()]
    main, _, sub = (parts[0] if parts else "application/octet-stream").lower().partition("/")
    if not _TOKEN.match(main or "") or not _TOKEN.match(sub or ""):
        main, sub = "application", "octet-stream"
    params = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        k, v = k.strip().lower(), v.strip().strip('"')
        if k == "method" and re.fullmatch(r"[A-Za-z-]{1,32}", v):      # nur method (text/calendar); charset setzt email selbst
            params[k] = v
    return main, sub, params


def safe_filename(subject: str | None, default: str = "message") -> str:
    base = _SAFE.sub("_", _clean(subject, 200)).strip(" ._-")[:60] or default
    return base + ".eml"


def build(*, from_: tuple[str | None, str] | None, to=(), cc=(), bcc=(), subject: str = "", date: datetime | None = None,
          message_id: str | None = None, in_reply_to: str | None = None, references: str | None = None,
          sender: tuple[str | None, str] | None = None, reply_to: str | None = None, text: str = "", html: str | None = None,
          attachments: list[tuple[str, str, bytes]] = (), extra_headers: dict | None = None,
          undisclosed: bool = False) -> bytes:
    msg = EmailMessage(policy=SMTP)
    f = address(*from_) if from_ else None
    if f is not None:
        msg["From"] = f
    s = address(*sender) if sender else None
    if s is not None:
        msg["Sender"] = s
    t = _addrs(to)
    if t:
        msg["To"] = t
    elif undisclosed:
        msg["To"] = "undisclosed-recipients:;"
    for hdr, items in (("Cc", cc), ("Bcc", bcc)):
        a = _addrs(items)
        if a:
            msg[hdr] = a
    rt = address(None, reply_to) if reply_to else None
    if rt is not None:
        msg["Reply-To"] = rt
    msg["Subject"] = _clean(subject)
    if date is not None:
        msg["Date"] = format_datetime(date)
    for hdr, val in (("Message-ID", message_id), ("In-Reply-To", in_reply_to)):
        ids = C.msgids(val)
        if ids:
            msg[hdr] = ids[0]
    refs = C.msgids(references)
    if refs:
        msg["References"] = " ".join(refs[-20:])
    for k, v in (extra_headers or {}).items():
        if re.fullmatch(r"X-[A-Za-z0-9-]{1,60}|Importance|Priority", k) and v is not None:
            msg[k] = _clean(str(v), 200)
    msg.set_content(text or "", subtype="plain", charset="utf-8")
    if html:
        msg.add_alternative(html, subtype="html", charset="utf-8")
    for filename, ctype, data in attachments or []:
        main, sub, params = _ctype(ctype)
        fn = _clean(filename, 200).replace("/", "_").replace("\\", "_") or "attachment"
        msg.add_attachment(bytes(data), maintype=main, subtype=sub, filename=fn, params=params)
    return msg.as_bytes(policy=SMTP)
