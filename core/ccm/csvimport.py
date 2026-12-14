"""CSV-Import: Prüfen beim Hochladen (Größe, Zeilen, Kodierung, Trennzeichen), Zuordnung vorschlagen, übernehmen.
Formeln am Zeilenanfang (=, +, -, @) werden entschärft, damit spätere Exporte keine CSV-Injection auslösen."""
from __future__ import annotations

import csv
import io
import re

from .content import valid_email
from .security import Fail

MAX_BYTES, MAX_ROWS = 2 * 1024 * 1024, 5000
FIELDS = ("email", "first_name", "last_name", "salutation", "organisation", "locale", "tags", "position", "department", "phone")
ALIASES = {
    "email": {"email", "e-mail", "mail", "email address", "e-mail-adresse", "địa chỉ email"},
    "first_name": {"first_name", "first name", "firstname", "given name", "vorname", "tên"},
    "last_name": {"last_name", "last name", "lastname", "surname", "family name", "nachname", "họ"},
    "salutation": {"salutation", "anrede", "greeting", "danh xưng", "xưng hô"},
    "organisation": {"organisation", "organization", "company", "firma", "tổ chức", "công ty"},
    "locale": {"locale", "language", "sprache", "ngôn ngữ"},
    "tags": {"tags", "tag", "groups", "gruppen", "nhóm"},
    "position": {"position", "job title", "job_title", "jobtitle", "funktion", "berufsbezeichnung", "chức vụ", "chức danh"},
    "department": {"department", "abteilung", "phòng ban", "bộ phận"},
    "phone": {"phone", "telephone", "telefon", "mobile", "mobile phone", "handy", "mobil", "điện thoại", "số điện thoại"},
}
LIMITS = {"first_name": 80, "last_name": 80, "salutation": 80, "organisation": 120, "locale": 5, "position": 120,
          "department": 120, "phone": 40}
# Strang Segmente: Zusatzziele "birthday" und "custom.<key>" (Typprüfung beim Übernehmen über ccm.r_segments)
BIRTHDAY_ALIASES = {"birthday", "date of birth", "dob", "geburtstag", "geburtsdatum", "ngày sinh", "sinh nhật"}


def is_extra(field: str) -> bool:
    return field == "birthday" or (field.startswith("custom.") and 8 <= len(field) <= 47)


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Fail(422, "csv_invalid", {"reason": "encoding"}) from None


def _defuse(v: str) -> str:
    v = (v or "").strip()
    return v[1:].strip() if v[:1] in ("=", "+", "-", "@", "\t") and not valid_email(v) else v


def parse(data: bytes) -> tuple[list[str], list[dict]]:
    if len(data) > MAX_BYTES:
        raise Fail(413, "file_too_large")
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = [c.strip() for c in (reader.fieldnames or []) if c and c.strip()]
    if not cols or len(cols) > 50:
        raise Fail(422, "csv_invalid", {"reason": "header"})
    rows = []
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            raise Fail(422, "csv_too_many_rows", {"max": MAX_ROWS})
        rows.append({(k or "").strip(): (v if isinstance(v, str) else "") for k, v in row.items() if k})
    return cols, rows


def suggest(cols: list[str], custom: dict[str, str] | None = None) -> dict[str, str]:
    """custom: {Spaltenname klein (Schlüssel oder Bezeichnung eines Kontaktfelds): "custom.<key>"}"""
    m = {}
    for c in cols:
        key = c.strip().lower()
        m[c] = next((f for f, names in ALIASES.items() if key in names), None) \
            or ("birthday" if key in BIRTHDAY_ALIASES else None) or (custom or {}).get(key) or "ignore"
    if "email" not in m.values():
        raise Fail(422, "csv_no_email_column")
    return m


def records(rows: list[dict], mapping: dict[str, str]) -> tuple[list[dict], list[dict]]:
    if list(mapping.values()).count("email") != 1:
        raise Fail(422, "invalid", {"fields": {"mapping": "exactly_one_email"}})
    good, errors, seen = [], [], set()
    for n, row in enumerate(rows, start=2):   # Zeile 1 = Kopf
        rec: dict = {"_row": n, "extra": {}}
        for col, field in mapping.items():
            if isinstance(field, str) and is_extra(field):
                rec["extra"][field] = (row.get(col, "") or "").strip()     # Rohwert; Typprüfung beim Übernehmen
                continue
            if field == "ignore" or field not in FIELDS:
                continue
            raw_v = row.get(col, "") or ""
            if field == "phone":   # Telefon: nur erlaubte Zeichen, führendes + als 00 (kein Formelanfang)
                raw_v = re.sub(r"[^0-9+()./ -]", "", raw_v).strip()
                raw_v = "00" + raw_v[1:].lstrip() if raw_v.startswith("+") else raw_v.lstrip("-")
            rec[field] = _defuse(raw_v)
        email = (rec.get("email") or "").strip()
        if not valid_email(email):
            errors.append({"row": n, "code": "email_invalid"}); continue
        norm = email.lower()
        if norm in seen:
            errors.append({"row": n, "code": "duplicate_in_file"}); continue
        seen.add(norm)
        for f, mx in LIMITS.items():
            if rec.get(f) and len(rec[f]) > mx:
                rec[f] = rec[f][:mx]
        rec["tags"] = [t.strip()[:40] for t in (rec.get("tags") or "").split("|") if t.strip()][:20]
        rec["email"], rec["email_norm"] = email, norm
        good.append(rec)
    return good, errors
