"""Webmail: Mails lesen (MIME zerlegen, HTML bereinigen) und bauen (neu, Antwort, Allen antworten, Weiterleiten, Entwurf).

- Lesen: email (Standardbibliothek, policy.default). HTML immer über content.clean_inbound_html (keine Skripte, Stile,
  Formulare, Ereignisse); entfernte Bilder werden standardmäßig blockiert (content.block_images) und gezählt. Ohne Proxy:
  „Bilder laden“ liefert die https-Bilder unverändert – der Absender erfährt dann die IP des Geräts (Hinweis in der UI).
- Teile werden über ihren Index in msg.walk() adressiert (part_id) – stabil für dieselbe Mail.
- Bauen: EmailMessage mit policy.SMTP (CRLF), Message-ID der Postfach-Domain, In-Reply-To/References aus der Quelle
  (höchstens 10 IDs), Bcc nie im Kopf der versendeten Mail (nur im Entwurf).
"""
from __future__ import annotations

import email
import email.utils
import html
import re
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from urllib.parse import quote

from . import content as C

MAX_PARSE = 50 * 1024 * 1024
MAX_TEXT = 2_000_000
PRIORITY = {"high": ("1 (Highest)", "high"), "low": ("5 (Lowest)", "low")}
_FNAME_BAD = re.compile(r'[\x00-\x1f\x7f"\\/]')


def _s(v) -> str:
    try:
        return str(v) if v is not None else ""
    except Exception:  # noqa: BLE001 – kaputte Kopfzeilen nie als Fehler
        return ""


def addresses(value: str) -> list[dict]:
    out = []
    for name, addr in email.utils.getaddresses([value or ""]):
        addr = (addr or "").strip()
        if not addr or "@" not in addr or len(addr) > 254:
            continue
        out.append({"name": (name or "").strip()[:200] or None, "email": addr.lower()})
    return out[:200]


def header_summary(raw_header: bytes) -> dict:
    """Kopfzeilen für Listen (FETCH BODY.PEEK[HEADER.FIELDS ...])."""
    h = email.message_from_bytes(raw_header or b"", policy=policy.default)
    refs = C.msgids(_s(h.get("references")))
    irt = (C.msgids(_s(h.get("in-reply-to"))) or [None])[0]
    mid = (C.msgids(_s(h.get("message-id"))) or [None])[0]
    ctype = _s(h.get("content-type")).lower()
    try:
        dt = email.utils.parsedate_to_datetime(_s(h.get("date"))) if h.get("date") else None
        if dt and dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, IndexError):
        dt = None
    return {"from": (addresses(_s(h.get("from"))) or [None])[0], "to": addresses(_s(h.get("to"))),
            "cc": addresses(_s(h.get("cc"))), "subject": _s(h.get("subject"))[:1000], "date": dt, "message_id": mid,
            "in_reply_to": irt, "references": refs,
            "has_attachments": ctype.startswith("multipart/mixed") or ctype.startswith("multipart/report"),
            "thread_root": (refs[0] if refs else irt) or mid, "priority": priority_of(raw_header)}


def _decode(part) -> str:
    try:
        v = part.get_content()
        if isinstance(v, bytes):
            v = v.decode("utf-8", "replace")
        return str(v)[:MAX_TEXT]
    except (LookupError, UnicodeError, ValueError, AssertionError, KeyError):
        data = part.get_payload(decode=True) or b""
        return data.decode("utf-8", "replace")[:MAX_TEXT]


def _is_attachment(part) -> bool:
    if part.is_multipart():
        return False
    disp = (part.get_content_disposition() or "").lower()
    if disp == "attachment":
        return True
    if part.get_filename():
        return True
    return part.get_content_maintype() not in ("text", "multipart")


def safe_filename(name: str | None, default: str = "attachment") -> str:
    n = _FNAME_BAD.sub("_", (name or "").strip())[:200].strip(". ")
    return n or default


def parse(raw: bytes, load_images: bool = False) -> dict:
    if len(raw or b"") > MAX_PARSE:
        raise ValueError("too_large")
    msg = email.message_from_bytes(raw or b"", policy=policy.default)
    body_parts = set()
    html_part = msg.get_body(preferencelist=("html",)) if not msg.get_content_maintype() == "message" else None
    text_part = msg.get_body(preferencelist=("plain",))
    html_raw = _decode(html_part) if html_part is not None else ""
    text = _decode(text_part) if text_part is not None else ""
    atts = []
    for i, part in enumerate(msg.walk()):
        if part is html_part or part is text_part:
            body_parts.add(i)
            continue
        if not _is_attachment(part):
            continue
        payload = part.get_payload(decode=True) or b""
        atts.append({"part_id": i, "filename": safe_filename(part.get_filename(), f"part-{i}"),
                     "content_type": part.get_content_type()[:100], "size": len(payload),
                     "inline": (part.get_content_disposition() or "") == "inline",
                     "content_id": (C.msgids(_s(part.get("content-id"))) or [None])[0]})
    blocked = 0
    clean = C.clean_inbound_html(html_raw) if html_raw else ""
    if clean and not load_images:
        clean, blocked = C.block_images(clean)
    summ = header_summary(raw.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in raw else raw.split(b"\n\n", 1)[0])
    return {**summ, "reply_to": addresses(_s(msg.get("reply-to"))), "bcc": addresses(_s(msg.get("bcc"))),
            "html": clean, "text": text, "remote_images_blocked": blocked, "attachments": atts[:200],
            "list_unsubscribe": bool(msg.get("list-unsubscribe")),
            "auto_submitted": _s(msg.get("auto-submitted")).lower() not in ("", "no")}


def attachment(raw: bytes, part_id: int) -> tuple[str, str, bytes] | None:
    msg = email.message_from_bytes(raw or b"", policy=policy.default)
    for i, part in enumerate(msg.walk()):
        if i == part_id and not part.is_multipart():
            return safe_filename(part.get_filename(), f"part-{i}"), part.get_content_type(), part.get_payload(decode=True) or b""
    return None


def content_disposition(filename: str) -> str:
    """attachment; ASCII-Ersatzname + RFC 5987 (UTF-8) – keine Anführungszeichen/Zeilenumbrüche aus dem Namen."""
    fn = safe_filename(filename)
    ascii_fn = re.sub(r"[^A-Za-z0-9._ -]", "_", fn)[:150] or "attachment"
    return f"attachment; filename=\"{ascii_fn}\"; filename*=UTF-8''{quote(fn, safe='')}"


# =====================================================================================================
# Antworten / Weiterleiten
# =====================================================================================================
_SUBJ_PREFIX = re.compile(r"^\s*((re|aw|fw|fwd|wg|tr|sv)\s*(\[\d+\])?\s*:\s*)+", re.I)


def reply_subject(s: str) -> str:
    return ("Re: " + _SUBJ_PREFIX.sub("", s or "").strip())[:250]


def forward_subject(s: str) -> str:
    return ("Fwd: " + _SUBJ_PREFIX.sub("", s or "").strip())[:250]


def thread_headers(src: dict) -> tuple[str | None, list[str]]:
    irt = src.get("message_id")
    refs = list(src.get("references") or [])
    if irt and irt not in refs:
        refs.append(irt)
    elif not irt and src.get("in_reply_to") and src["in_reply_to"] not in refs:
        refs.append(src["in_reply_to"])
    return irt, refs[-10:]


def _dedupe(lst: list[dict], skip: set[str]) -> list[dict]:
    out, seen = [], set(skip)
    for a in lst:
        e = (a.get("email") or "").lower()
        if e and e not in seen:
            seen.add(e)
            out.append({"email": e, "name": a.get("name")})
    return out


def reply_fields(src: dict, mode: str, own: set[str]) -> dict:
    """mode: reply | reply_all | forward | draft. own: Adressen des Postfachs (und seiner Aliasse), klein geschrieben."""
    irt, refs = thread_headers(src)
    sender = src.get("from") or {}
    if mode == "draft":
        return {"to": src.get("to") or [], "cc": src.get("cc") or [], "bcc": src.get("bcc") or [], "subject": src.get("subject") or "",
                "in_reply_to": src.get("in_reply_to"), "references": src.get("references") or [], "html": src.get("html") or "",
                "text": src.get("text") or ""}
    if mode == "forward":
        return {"to": [], "cc": [], "bcc": [], "subject": forward_subject(src.get("subject") or ""), "in_reply_to": None,
                "references": refs, "quote_html": quote_html(src, forward=True)}
    from_me = (sender.get("email") or "").lower() in own
    if from_me:            # Antwort auf eigene gesendete Mail: an die ursprünglichen Empfänger
        to = _dedupe(src.get("to") or [], own)
        cc = _dedupe(src.get("cc") or [], own | {a["email"] for a in to}) if mode == "reply_all" else []
    else:
        to = _dedupe(src.get("reply_to") or ([sender] if sender else []), set())
        cc = []
        if mode == "reply_all":
            cc = _dedupe((src.get("to") or []) + (src.get("cc") or []), own | {a["email"] for a in to})
    return {"to": to, "cc": cc, "bcc": [], "subject": reply_subject(src.get("subject") or ""), "in_reply_to": irt,
            "references": refs, "quote_html": quote_html(src, forward=False)}


def _addr_text(lst) -> str:
    return ", ".join((f"{a.get('name')} <{a.get('email')}>" if a.get("name") else str(a.get("email") or "")) for a in (lst or []))


def quote_html(src: dict, forward: bool) -> str:
    """Zitat für den Editor (bereinigt mit content.clean_html, ohne Bilder/Tabellen)."""
    e = html.escape
    when = src["date"].isoformat() if isinstance(src.get("date"), datetime) else ""
    sender = _addr_text([src["from"]]) if src.get("from") else ""
    if forward:
        rows = [("From", sender), ("Date", when), ("Subject", src.get("subject") or ""), ("To", _addr_text(src.get("to"))),
                ("Cc", _addr_text(src.get("cc")))]
        head = "<br>".join(f"{e(k)}: {e(v)}" for k, v in rows if v)
        intro = f"<p><br></p><p>---------- Forwarded message ----------<br>{head}</p>"
    else:
        intro = f"<p><br></p><p>{e(when)} – {e(sender)}:</p>"
    body = src.get("html") or ""
    if not body:
        body = e((src.get("text") or "")[:150_000]).replace("\n", "<br>")
    out = C.clean_html(f"{intro}<blockquote>{body}</blockquote>")
    if len(out) > 300_000:
        out = C.clean_html(f"{intro}<blockquote>{e((src.get('text') or '')[:150_000]).replace(chr(10), '<br>')}</blockquote>")
    return out


# =====================================================================================================
# Bauen
# =====================================================================================================
def _fmt(a: dict) -> str:
    name = (a.get("name") or "").replace("\r", " ").replace("\n", " ").strip()[:120]
    return email.utils.formataddr((name, a["email"])) if name else a["email"]


def build(*, from_addr: str, from_name: str | None, to: list[dict], cc: list[dict], bcc: list[dict], subject: str,
          html_body: str, text_body: str, message_id: str, in_reply_to: str | None = None, references: list[str] | None = None,
          attachments: list[tuple[str, str, bytes]] = (), attach_messages: list[tuple[str, bytes]] = (),
          include_bcc: bool = False, when: datetime | None = None, priority: str = "normal") -> bytes:
    """Fertige Mail als Bytes (CRLF). subject/Namen sind vorher geprüft (keine Zeilenumbrüche)."""
    m = EmailMessage(policy=policy.SMTP)
    m["From"] = _fmt({"email": from_addr, "name": from_name})
    if to:
        m["To"] = ", ".join(_fmt(a) for a in to)
    if cc:
        m["Cc"] = ", ".join(_fmt(a) for a in cc)
    if include_bcc and bcc:
        m["Bcc"] = ", ".join(_fmt(a) for a in bcc)
    m["Subject"] = C.safe_header(subject, 250)
    m["Date"] = email.utils.format_datetime(when or datetime.now(timezone.utc))
    m["Message-ID"] = message_id
    irt = (C.msgids(in_reply_to or "") or [None])[0]
    if irt:
        m["In-Reply-To"] = irt
    refs = [r for r in (references or []) if C.msgids(r) == [r]][-10:]
    if refs:
        m["References"] = " ".join(refs)
    m["MIME-Version"] = "1.0"
    m["X-Mailer"] = "RyhCC Mail"
    if priority in PRIORITY:
        xp, imp = PRIORITY[priority]
        m["X-Priority"] = xp
        m["Importance"] = imp
    m.set_content(text_body or " ", subtype="plain", charset="utf-8")
    if html_body:
        m.add_alternative(html_body, subtype="html", charset="utf-8")
    for fname, ctype, data in attachments:
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        m.add_attachment(data, maintype=maintype or "application", subtype=subtype or "octet-stream",
                         filename=safe_filename(fname))
    for fname, raw in attach_messages:
        inner = email.message_from_bytes(raw, policy=policy.default)
        m.add_attachment(inner, filename=safe_filename(fname, "message.eml"))
    return m.as_bytes(policy=policy.SMTP)


def new_message_id(domain: str) -> str:
    return email.utils.make_msgid(idstring="ryhcc", domain=domain)


def priority_of(raw_header: bytes) -> str:
    h = email.message_from_bytes(raw_header or b"", policy=policy.default)
    xp, imp = _s(h.get("x-priority")).strip()[:1], _s(h.get("importance")).strip().lower()
    if xp in ("1", "2") or imp == "high":
        return "high"
    if xp in ("4", "5") or imp == "low":
        return "low"
    return "normal"
