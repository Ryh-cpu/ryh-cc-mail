"""Suchoperatoren in einer Eingabezeile → strukturierte Abfrage (wiederverwendbar: Webmail und Org-Posteingang).

Unterstützt (Groß-/Kleinschreibung der Operatoren egal, Werte mit Leerzeichen in "…"):
  from:  to:  subject:  tag:  after:YYYY-MM-DD  before:YYYY-MM-DD  has:attachment  is:starred  is:unread  is:read
  alles andere = Freitext (UND-verknüpft). Ein vorangestelltes „-“ ist nicht unterstützt und gilt als Freitext.
Ergebnis (Query): from/to/subject/tags/text = Listen von Zeichenketten; after/before = date|None; has_attachment/starred/
unread = True|False|None; errors = Liste ungültiger Teile (z. B. {"token": "after:2026-13-01", "reason": "invalid_date"}).
Der Parser baut KEINE Datenbank- oder IMAP-Syntax; die Übersetzung macht der Aufrufer (z. B. imapgw.build_search) mit eigener
Prüfung/Escaping. Grenzen: Eingabe höchstens 500 Zeichen, höchstens 20 Teile, jeder Wert höchstens 200 Zeichen, keine
Steuerzeichen.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

MAX_LEN, MAX_TERMS, MAX_VALUE = 500, 20, 200
_TOKEN = re.compile(r'(?:(?P<key>[A-Za-z]+):)?(?:"(?P<q>[^"]*)"|(?P<v>\S+))')
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
OPERATORS = ("from", "to", "subject", "tag", "after", "before", "has", "is")


class QueryError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass
class Query:
    text: list[str] = field(default_factory=list)
    from_: list[str] = field(default_factory=list)
    to: list[str] = field(default_factory=list)
    subject: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    after: date | None = None
    before: date | None = None
    has_attachment: bool | None = None
    starred: bool | None = None
    unread: bool | None = None
    errors: list[dict] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.text or self.from_ or self.to or self.subject or self.tags or self.after or self.before
                    or self.has_attachment is not None or self.starred is not None or self.unread is not None)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["from"] = d.pop("from_")
        return d


def parse(q: str | None, strict: bool = False) -> Query:
    """strict=True: ungültige Operatorwerte → QueryError (statt Eintrag in errors)."""
    q = q or ""
    if len(q) > MAX_LEN:
        raise QueryError("too_long")
    if _CTRL.search(q):
        raise QueryError("control_characters")
    out = Query()
    n = 0
    for m in _TOKEN.finditer(q):
        n += 1
        if n > MAX_TERMS:
            raise QueryError("too_many_terms")
        key = (m.group("key") or "").lower()
        val = m.group("q") if m.group("q") is not None else (m.group("v") or "")
        val = val.strip()
        if len(val) > MAX_VALUE:
            raise QueryError("value_too_long")
        tok = m.group(0)

        def bad(reason: str):
            if strict:
                raise QueryError(reason)
            out.errors.append({"token": tok[:MAX_VALUE], "reason": reason})

        if key and key not in OPERATORS:          # z. B. „Re:Angebot“ → Freitext
            if val or m.group("q") is not None:
                out.text.append(tok if m.group("q") is None else f"{m.group('key')}:{val}")
            continue
        if not key:
            if val:
                out.text.append(val)
            continue
        if not val:
            bad("empty_value")
            continue
        if key == "from":
            out.from_.append(val)
        elif key == "to":
            out.to.append(val)
        elif key == "subject":
            out.subject.append(val)
        elif key == "tag":
            out.tags.append(val)
        elif key in ("after", "before"):
            try:
                d = date.fromisoformat(val)
            except ValueError:
                bad("invalid_date")
                continue
            setattr(out, key, d)
        elif key == "has":
            if val.lower() in ("attachment", "attachments"):
                out.has_attachment = True
            else:
                bad("unknown_value")
        elif key == "is":
            v = val.lower()
            if v in ("starred", "flagged"):
                out.starred = True
            elif v == "unread":
                out.unread = True
            elif v == "read":
                out.unread = False
            else:
                bad("unknown_value")
    if out.after and out.before and out.after >= out.before:
        if strict:
            raise QueryError("after_not_before")
        out.errors.append({"token": "after/before", "reason": "after_not_before"})
    return out
