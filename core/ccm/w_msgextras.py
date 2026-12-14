"""Strang Nachrichten-Extras – Worker-Seite und ICS-Einladungen.

- `invite_ics(...)`: RFC-5545-Einladung (METHOD:REQUEST, UID, DTSTAMP, ORGANIZER, ATTENDEE je Empfänger). Baut auf den
  geprüften Grundbausteinen aus `ccm.ics` (Strang Veranstaltungen) auf: TEXT-Maskierung, Faltung bei 75 Oktetten, UTC-Zeiten.
- `job_identity(cur, job, s)` und `finish(cur, job, m, s, rcpts, payload, headers)`: Haken für `worker.build_payload`
  (Patch docs/patches/msgx-worker.patch). Absenderidentität/Vertretung (From, Sender), Priorität (X-Priority, Importance) und
  die Einladung je Job (ATTENDEE nur die Empfänger dieses Jobs, nie Bcc).
Keine eigene Warteschlange: ROUNDS bleibt leer."""
from __future__ import annotations

import base64
import re
from datetime import datetime, timezone

from . import content as C
from .ics import escape_text, fold, utc

ROUNDS: list = []

PRODID = "-//RyhCC Mail//Invite 1.0//EN"
INVITE_CTYPE = "text/calendar; method=REQUEST; charset=UTF-8"
PRIORITY_HEADERS = {"high": {"X-Priority": "1 (Highest)", "Importance": "High"},
                    "low": {"X-Priority": "5 (Lowest)", "Importance": "Low"}}
_TZ = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}")
_UID = re.compile(r"[A-Za-z0-9@._-]{1,200}")
_CTL = re.compile(r"[\x00-\x1f\x7f]")


def _cn(name: str | None) -> str:
    """Parameterwert CN als quoted-string (RFC 5545 3.1): ohne DQUOTE und Steuerzeichen, höchstens 80 Zeichen."""
    n = " ".join(_CTL.sub(" ", (name or "").replace('"', "")).split())[:80]
    return f';CN="{n}"' if n else ""


def _mailto(email: str | None) -> str | None:
    e = (email or "").strip().lower()
    if not C.valid_email(e) or ":" in e or _CTL.search(e):
        return None
    return "mailto:" + e


def invite_ics(*, uid: str, title: str, starts_at: datetime, ends_at: datetime, organizer: tuple[str | None, str],
               attendees: list[tuple[str | None, str]] = (), location: str = "", description: str = "",
               tzid: str | None = None, sequence: int = 0, dtstamp: datetime | None = None) -> bytes:
    if not _UID.fullmatch(uid or ""):
        raise ValueError("uid")
    if ends_at <= starts_at:
        raise ValueError("ends_at")
    org_uri = _mailto(organizer[1])
    if not org_uri:
        raise ValueError("organizer")
    summary = " ".join((title or "").split())          # einzeilig: Zeilenumbrüche im Titel werden zu Leerzeichen
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:{PRODID}", "CALSCALE:GREGORIAN", "METHOD:REQUEST"]
    if tzid and _TZ.fullmatch(tzid):
        lines.append(f"X-WR-TIMEZONE:{tzid}")
    lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{utc(dtstamp or datetime.now(timezone.utc))}",
              f"DTSTART:{utc(starts_at)}", f"DTEND:{utc(ends_at)}", f"SEQUENCE:{max(0, int(sequence))}",
              f"SUMMARY:{escape_text(summary)}"]
    if description:
        lines.append(f"DESCRIPTION:{escape_text(description)}")
    if location:
        lines.append(f"LOCATION:{escape_text(' '.join(location.split()))}")
    lines.append(f"ORGANIZER{_cn(organizer[0])}:{org_uri}")
    seen = {org_uri}
    for name, email in attendees:
        uri = _mailto(email)
        if not uri or uri in seen:
            continue
        seen.add(uri)
        lines.append(f"ATTENDEE{_cn(name)};CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:{uri}")
    lines += ["STATUS:CONFIRMED", "TRANSP:OPAQUE", "END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(fold(x) for x in lines) + "\r\n").encode("utf-8")


def _fmt(name: str | None, email: str) -> str:
    n = (name or "").replace('"', "").replace("<", "").replace(">", "").replace("\r", "").replace("\n", "").strip()
    return f'"{n}" <{email}>' if n else email


# ---------------------------------------------------------------- Haken für worker.build_payload
def job_identity(cur, job: dict, s: dict) -> tuple[dict, dict]:
    """-> (Absenderzeile, zusätzliche Kopfzeilen). Prüft die gewählte Identität zum Versandzeitpunkt erneut
    (Vertretung entzogen, Mitglied deaktiviert, Domain nicht mehr verifiziert -> LookupError, Job scheitert ohne Versand)."""
    if job.get("kind") == "campaign" or not job.get("message_id"):
        return s, {}
    cur.execute("SELECT ccm.msgx_job_extras(%s) AS x", (job["job_id"],))
    row = cur.fetchone()
    x = row["x"] if row else None
    if not x:
        return s, {}
    if x.get("error"):
        raise LookupError(x["error"])
    headers = dict(PRIORITY_HEADERS.get(x.get("priority") or "normal", {}))
    if x.get("identity_id"):
        if str(x["sender_id"]) != str(s["sender_id"]):
            cur.execute("SELECT * FROM ccm.sender_identities WHERE sender_id = %s", (x["sender_id"],))
            s = cur.fetchone()
            if not s:
                raise LookupError("identity_not_allowed")
        s = {**s, "from_email": x["from_email"], "from_name": x["from_name"]}
        if x.get("mode") == "on_behalf":
            if not C.valid_email(x.get("sender_email") or ""):
                raise LookupError("identity_not_allowed")
            headers["Sender"] = _fmt(x.get("sender_name"), x["sender_email"])
    return s, headers


def finish(cur, job: dict, m: dict, s: dict, rcpts: list[dict], payload: dict, headers: dict) -> dict:
    """Kopfzeilen ergänzen; Einladung je Job neu erzeugen (ORGANIZER = tatsächlicher Absender, ATTENDEE = Empfänger
    dieses Jobs ohne Bcc). Fehlt die Verknüpfung (Anhang entfernt), bleibt der Anhang unverändert."""
    if headers:
        payload.setdefault("headers", {}).update(headers)
    if job.get("kind") == "campaign" or not payload.get("attachments"):
        return payload
    cur.execute("SELECT * FROM ccm.message_invites WHERE message_id = %s", (m["message_id"],))
    inv = cur.fetchone()
    if not inv:
        return payload
    cur.execute("SELECT attachment_id FROM ccm.message_attachments WHERE message_id = %s ORDER BY position", (m["message_id"],))
    ids = [r["attachment_id"] for r in cur.fetchall()]
    if inv["attachment_id"] not in ids or len(ids) != len(payload["attachments"]):
        return payload
    idx = ids.index(inv["attachment_id"])
    att = [(r.get("name"), r["email"]) for r in rcpts if r.get("role") in ("to", "cc", "individual")]
    data = invite_ics(uid=inv["uid"], title=inv["title"], starts_at=inv["starts_at"], ends_at=inv["ends_at"],
                      organizer=(s.get("from_name"), s["from_email"]), attendees=att, location=inv["location"] or "",
                      description=inv["description"] or "", tzid=inv["timezone"], sequence=inv["sequence"])
    payload["attachments"][idx] = {"filename": "invite.ics", "content_type": INVITE_CTYPE,
                                   "content": base64.b64encode(data).decode()}
    return payload
