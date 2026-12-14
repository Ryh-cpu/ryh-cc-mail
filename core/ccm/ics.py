"""Schlanker iCalendar-Generator (RFC 5545) für Veranstaltungseinladungen: ein VEVENT, METHOD:PUBLISH.
- Zeiten immer in UTC (Form "YYYYMMDDTHHMMSSZ"); die Zeitzone der Veranstaltung steht nur informativ in X-WR-TIMEZONE.
  (RFC 5545 3.3.5 Form #2 – kein VTIMEZONE nötig; Kalender zeigen die Zeit in der Zone des Betrachters korrekt an.)
- TEXT-Werte werden nach 3.3.11 maskiert (Backslash, Semikolon, Komma, Zeilenumbruch -> \\n).
- Zeilen werden nach 3.1 bei höchstens 75 Oktetten gefaltet (Fortsetzung mit einem Leerzeichen), ohne UTF-8-Zeichen zu zerteilen.
- Zeilenende immer CRLF. Keine Teilnehmerdaten (ATTENDEE) – die Datei ist für alle Eingeladenen gleich."""
from __future__ import annotations

import re
from datetime import datetime, timezone

PRODID = "-//RyhCC Mail//Events 1.0//EN"
_CTL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def escape_text(value: str) -> str:
    v = _CTL.sub("", value or "")
    v = v.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return v.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")


def fold(line: str, limit: int = 75) -> str:
    """Eine Inhaltszeile in Stücke zu höchstens `limit` Oktetten (inkl. führendem Leerzeichen der Fortsetzungen)."""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return line
    parts, cur, size, first = [], "", 0, True
    for ch in line:
        n = len(ch.encode("utf-8"))
        cap = limit if first else limit - 1
        if size + n > cap:
            parts.append(cur)
            cur, size, first = "", 0, False
        cur += ch
        size += n
    parts.append(cur)
    return "\r\n ".join(parts)


def utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _uri(v: str | None) -> str | None:
    """URI-Werte werden nicht maskiert; nur https ohne Leer- und Steuerzeichen."""
    if not v or not re.fullmatch(r"https://[^\s<>\"\\]+", v) or _CTL.search(v):
        return None
    return v


def event_ics(*, uid: str, start: datetime, end: datetime, summary: str, description: str = "", location: str = "",
              url: str | None = None, tzid: str | None = None, organizer_name: str = "", cancelled: bool = False,
              sequence: int = 0, dtstamp: datetime | None = None) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9@._-]{1,200}", uid or ""):
        raise ValueError("uid")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    if tzid and re.fullmatch(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}", tzid):
        lines.append(f"X-WR-TIMEZONE:{tzid}")
    lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{utc(dtstamp or datetime.now(timezone.utc))}",
              f"DTSTART:{utc(start)}", f"DTEND:{utc(end)}", f"SEQUENCE:{max(0, int(sequence))}",
              f"SUMMARY:{escape_text(summary)}"]
    if description:
        lines.append(f"DESCRIPTION:{escape_text(description)}")
    if location:
        lines.append(f"LOCATION:{escape_text(location)}")
    u = _uri(url)
    if u:
        lines.append(f"URL:{u}")
    if organizer_name:
        # ohne mailto: kein Antwortweg über den Kalender; Rückmeldung nur über den persönlichen Link
        lines.append(f"X-RYHCC-ORGANIZER:{escape_text(organizer_name)}")
    lines += [f"STATUS:{'CANCELLED' if cancelled else 'CONFIRMED'}", "TRANSP:OPAQUE", "END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(fold(x) for x in lines) + "\r\n").encode("utf-8")
