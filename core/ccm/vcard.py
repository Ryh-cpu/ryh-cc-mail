"""Strang Migrationscenter: Kontakt-Formate für den Umzug – vCard 3.0/4.0 (auch 2.1 mit Quoted-Printable, soweit üblich)
und CSV-Exporte von Google Kontakte, Outlook/Microsoft 365 und Zoho. Alles wird in eine einheitliche CSV mit festen
Spalten umgewandelt und dann über die bestehende Import-Pipeline übernommen (ccm.imports → /api/contacts/imports/{id}/commit;
Prüfung, Formelschutz, Kontingent, Kontaktfelder, Geburtstag – unverändert aus app.py/csvimport.py).

Übernommen werden nur Felder, die RyhCC-Kontakte kennen: E-Mail (eine Adresse je Kontakt – die bevorzugte bzw. erste),
Vor-/Nachname, Anrede (Namenspräfix), Organisation, Sprache, Tags (Kategorien/Labels), Geburtstag (nur mit Jahr).
Telefon und Position nur, wenn die Organisation passende Kontaktfelder hat (custom.<key>, Zuordnung beim Hochladen).
Alles andere (Adressen, Notizen, Fotos, Schlüssel, URLs …) wird bewusst verworfen. Einwilligungen werden NIE übernommen.

Robustheit: Größen-/Mengengrenzen, Steuerzeichen werden entfernt, Werte gekürzt, Formeln am Anfang entschärft
(zusätzlich beim Übernehmen durch csvimport), fehlerhafte Karten werden gezählt statt den ganzen Import abzubrechen."""
from __future__ import annotations

import csv
import io
import quopri
import re
from datetime import date

from .content import valid_email
from .security import Fail

MAX_BYTES = 2 * 1024 * 1024
MAX_CARDS = 5000
MAX_PROPS = 300
MAX_VALUE = 2000
COLUMNS = ["email", "first_name", "last_name", "salutation", "organisation", "locale", "tags", "birthday", "phone", "job_title"]
LIMITS = {"email": 254, "first_name": 80, "last_name": 80, "salutation": 80, "organisation": 120, "locale": 5, "phone": 40,
          "job_title": 120}
_CTRL = re.compile(r"[\x00-\x1f\x7f  ‪-‮⁦-⁩]")
_PHONE = re.compile(r"[^0-9+()\-./ ]")
PRESETS = ("vcard", "google_csv", "outlook_csv", "zoho_csv")


def clean(v: str | None, maxlen: int) -> str:
    """Steuer- und Richtungszeichen entfernen, Leerraum zusammenfassen, Formelbeginn entschärfen, kürzen."""
    s = _CTRL.sub(" ", v or "")
    s = re.sub(r"\s+", " ", s).strip()
    while s[:1] in ("=", "+", "-", "@", "|") and not valid_email(s):
        s = s[1:].strip()
    return s[:maxlen]


def phone(v: str | None) -> str:
    """Nur Ziffern und + ( ) - . / Leerzeichen; führendes „+“ wird zu „00“ (der Formelschutz des Imports würde es
    sonst entfernen)."""
    t = _PHONE.sub("", _CTRL.sub(" ", v or "")).strip()
    if t.startswith("+"):
        t = "00" + t[1:].lstrip()
    t = t.lstrip("-./ ")
    return re.sub(r"\s+", " ", t)[:40]


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            raise Fail(422, "file_invalid", {"reason": "encoding"}) from None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def norm_birthday(s: str | None, us_order: bool = False) -> str:
    """-> 'YYYY-MM-DD' oder '' (ohne Jahr, leer, ungültig). Formate: ISO, YYYYMMDD, Zeitanteil, D.M.YYYY, M/D/YYYY (US)
    bzw. D/M/YYYY; „--MM-DD“ (vCard ohne Jahr) und Outlook-Leerwerte (0/0/00) → ''."""
    s = (s or "").strip()
    if not s or s.startswith("--") or s.replace("0", "").strip("/.-") == "":
        return ""
    s = s.split("T", 1)[0].strip()
    y = m = d = None
    if re.fullmatch(r"\d{8}", s):
        y, m, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", s):
        y, m, d = (int(x) for x in s.split("-"))
    elif re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", s):
        d, m, y = (int(x) for x in s.split("."))
    elif re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", s):
        a, b, y = (int(x) for x in s.split("/"))
        m, d = (a, b) if (us_order and a <= 12) or b > 12 else (b, a)
    else:
        return ""
    try:
        v = date(y, m, d)
    except ValueError:
        return ""
    return v.isoformat() if date(1900, 1, 1) <= v <= date(2100, 12, 31) else ""


# ===================================================================================================== vCard
def _unescape(v: str) -> str:
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _split_unescaped(v: str, sep: str) -> list[str]:
    parts, cur, i = [], [], 0
    while i < len(v):
        ch = v[i]
        if ch == "\\" and i + 1 < len(v):
            cur.append(v[i:i + 2])
            i += 2
            continue
        if ch == sep:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return [_unescape(p) for p in parts]


def _parse_line(line: str) -> tuple[str, dict, str] | None:
    """'[group.]NAME;PARAM=a,b;FLAG:wert' -> (NAME, {PARAM: [werte]}, wert). Doppelpunkt in Anführungszeichen beachten."""
    q, idx = False, -1
    for i, ch in enumerate(line):
        if ch == '"':
            q = not q
        elif ch == ":" and not q:
            idx = i
            break
    if idx <= 0:
        return None
    head, value = line[:idx], line[idx + 1:]
    parts = head.split(";")
    name = parts[0].split(".")[-1].strip().upper()
    if not re.fullmatch(r"[A-Z0-9-]{1,40}", name):
        return None
    params: dict[str, list[str]] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params.setdefault(k.strip().upper(), []).extend(x.strip().strip('"').lower() for x in v.split(","))
        elif p.strip():
            params.setdefault("TYPE", []).append(p.strip().lower())       # vCard 2.1: ;WORK;PREF
    return name, params, value


def _logical_lines(text: str) -> list[str]:
    out: list[str] = []
    qp_open = False
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and out and not qp_open:
            out[-1] += raw[1:]
            continue
        if qp_open and out:
            out[-1] = out[-1][:-1] + raw          # Quoted-Printable: weiches Zeilenende „=“
        else:
            out.append(raw)
        head = out[-1].split(":", 1)[0].upper()
        qp_open = "QUOTED-PRINTABLE" in head and out[-1].endswith("=")
    return out


def _qp(value: str, params: dict) -> str:
    if "quoted-printable" in params.get("ENCODING", []):
        cs = (params.get("CHARSET") or ["utf-8"])[0]
        try:
            return quopri.decodestring(value.encode("latin-1", "replace")).decode(cs, "replace")
        except LookupError:
            return quopri.decodestring(value.encode("latin-1", "replace")).decode("utf-8", "replace")
    return value


def _pref(params: dict) -> int:
    if "pref" in params.get("TYPE", []):
        return 0
    try:
        return int((params.get("PREF") or ["100"])[0])
    except ValueError:
        return 100


def _card_row(props: list[tuple[str, dict, str]], stats: dict) -> dict:
    row = {c: "" for c in COLUMNS}
    emails, phones, tags = [], [], []
    fn = ""
    for name, params, raw in props:
        value = _qp(raw, params)
        if name == "EMAIL":
            e = _unescape(value).strip()
            e = e[7:] if e.lower().startswith("mailto:") else e
            emails.append((_pref(params), len(emails), e))
        elif name == "N":
            n = _split_unescaped(value, ";") + [""] * 5
            row["last_name"], row["first_name"] = clean(n[0], 80), clean(" ".join(x for x in (n[1], n[2]) if x.strip()), 80)
            row["salutation"] = clean(n[3], 80)
        elif name == "FN":
            fn = _unescape(value)
        elif name == "ORG":
            row["organisation"] = clean(_split_unescaped(value, ";")[0], 120)
        elif name == "TITLE":
            row["job_title"] = clean(_unescape(value), 120)
        elif name == "TEL":
            t = _unescape(value).strip()
            t = t[4:] if t.lower().startswith("tel:") else t
            phones.append((_pref(params), len(phones), phone(t)))
        elif name == "BDAY":
            b = norm_birthday(_unescape(value))
            if not b and value.strip():
                stats["birthdays_skipped"] += 1
            row["birthday"] = b
        elif name == "CATEGORIES":
            tags += [clean(t, 40) for t in _split_unescaped(value, ",")]
        elif name == "LANG":
            lang = _unescape(value).strip().lower()[:2]
            if lang in ("en", "de", "vi"):
                row["locale"] = lang
    if not row["first_name"] and not row["last_name"] and fn:
        row["first_name"] = clean(fn, 80)
    emails.sort()
    valid = [e for _, _, e in emails if valid_email(e)]
    row["email"] = (valid[0] if valid else (emails[0][2] if emails else ""))[:254]
    if len(valid) > 1:
        stats["secondary_emails_ignored"] += len(valid) - 1
    phones.sort()
    row["phone"] = next((p for _, _, p in phones if p), "")
    row["tags"] = "|".join(sorted({t.replace("|", " ") for t in tags if t})[:20])
    if row["email"] and not valid:
        row["email"] = clean(row["email"], 254)
    return row


def parse_vcards(data: bytes) -> tuple[list[dict], dict]:
    """-> (Zeilen mit COLUMNS, Statistik). Fehlerhafte Karten (BEGIN ohne END, zu viele Eigenschaften) zählen als 'malformed'."""
    if len(data) > MAX_BYTES:
        raise Fail(413, "file_too_large")
    text = _decode(data)
    stats = {"cards": 0, "malformed": 0, "secondary_emails_ignored": 0, "birthdays_skipped": 0}
    rows: list[dict] = []
    props: list | None = None
    broken = False
    for line in _logical_lines(text):
        if not line.strip():
            continue
        up = line.strip().upper()
        if up == "BEGIN:VCARD":
            if props is not None:                 # verschachtelt/ohne END: vorherige Karte verwerfen
                stats["malformed"] += 1
            props, broken = [], False
            continue
        if up == "END:VCARD":
            if props is None:
                continue
            stats["cards"] += 1
            if broken:
                stats["malformed"] += 1
            else:
                rows.append(_card_row(props, stats))
                if len(rows) > MAX_CARDS:
                    raise Fail(422, "too_many_contacts", {"max": MAX_CARDS})
            props = None
            continue
        if props is None:
            continue
        p = _parse_line(line)
        if p is None:
            continue
        if len(props) >= MAX_PROPS or len(p[2]) > 100_000:
            broken = True
            continue
        if p[0] in ("EMAIL", "N", "FN", "ORG", "TITLE", "TEL", "BDAY", "CATEGORIES", "LANG"):
            props.append((p[0], p[1], p[2][:MAX_VALUE]))
    if props is not None:
        stats["malformed"] += 1
    if not rows:
        raise Fail(422, "file_invalid", {"reason": "no_vcards"})
    return rows, stats


# ===================================================================================================== CSV-Voreinstellungen
# Spaltennamen (klein) je Anbieter. Mehrere Kandidaten: die erste vorhandene, nicht leere Spalte gewinnt.
CSV_PRESETS: dict[str, dict] = {
    "google_csv": {
        "email": ["e-mail 1 - value", "email 1 - value", "e-mail 2 - value"],
        "first_name": ["given name", "first name"], "last_name": ["family name", "last name"],
        "salutation": ["name prefix"], "organisation": ["organization 1 - name", "organization name"],
        "job_title": ["organization 1 - title", "organization title"], "birthday": ["birthday"],
        "phone": ["phone 1 - value", "phone 2 - value"], "tags": ["group membership", "labels"],
        "_fallback_name": ["name", "file as"], "_tag_sep": " ::: ", "_multi_sep": " ::: ", "_us_dates": False},
    "outlook_csv": {
        "email": ["e-mail address", "email address", "e-mail-adresse", "e-mail 2 address", "e-mail-adresse 2"],
        "first_name": ["first name", "vorname"], "last_name": ["last name", "nachname"],
        "salutation": ["title", "anrede"], "organisation": ["company", "firma"],
        "job_title": ["job title", "position"], "birthday": ["birthday", "geburtstag"],
        "phone": ["mobile phone", "business phone", "home phone", "mobiltelefon", "telefon geschäftlich", "telefon privat"],
        "tags": ["categories", "kategorien"], "_fallback_name": ["display name", "anzeigename"], "_tag_sep": ";",
        "_multi_sep": None, "_us_dates": True},
    "zoho_csv": {
        "email": ["email address", "primary email", "email", "e-mail address", "secondary email"],
        "first_name": ["first name"], "last_name": ["last name"], "salutation": ["salutation", "title"],
        "organisation": ["company", "company name", "organization"], "job_title": ["job title", "designation"],
        "birthday": ["birthday", "date of birth"], "phone": ["mobile phone", "mobile", "work phone", "phone"],
        "tags": ["category", "categories", "groups"], "_fallback_name": ["display name", "full name"], "_tag_sep": ";",
        "_multi_sep": None, "_us_dates": False},
}
_GOOGLE_SYSTEM_LABELS = {"* mycontacts", "* starred", "mycontacts", "starred", "* other contacts", "* friends", "* family",
                         "* coworkers"}


def _read_csv(data: bytes) -> tuple[list[str], list[dict]]:
    if len(data) > MAX_BYTES:
        raise Fail(413, "file_too_large")
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    cols = [c.strip() for c in (reader.fieldnames or []) if c and c.strip()]
    if not cols or len(cols) > 300:
        raise Fail(422, "csv_invalid", {"reason": "header"})
    rows = []
    for i, r in enumerate(reader):
        if i >= MAX_CARDS:
            raise Fail(422, "too_many_contacts", {"max": MAX_CARDS})
        rows.append({(k or "").strip().lower(): (v if isinstance(v, str) else "") for k, v in r.items() if k})
    return cols, rows


def _first(r: dict, names: list[str]) -> str:
    for n in names:
        v = (r.get(n) or "").strip()
        if v:
            return v
    return ""


def parse_csv_preset(data: bytes, preset: str) -> tuple[list[dict], dict]:
    if preset not in CSV_PRESETS:
        raise Fail(422, "invalid", {"fields": {"preset": "invalid"}})
    p = CSV_PRESETS[preset]
    cols, src = _read_csv(data)
    low = {c.lower() for c in cols}
    if not any(n in low for n in p["email"]):
        raise Fail(422, "csv_no_email_column", {"preset": preset})
    stats = {"cards": len(src), "malformed": 0, "secondary_emails_ignored": 0, "birthdays_skipped": 0}
    rows = []
    for r in src:
        row = {c: "" for c in COLUMNS}
        raw_email = _first(r, p["email"])
        cands = [x.strip() for x in (raw_email.split(p["_multi_sep"]) if p["_multi_sep"] else [raw_email]) if x.strip()]
        valid = [x for x in cands if valid_email(x)]
        others = sum(1 for n in p["email"][1:] if valid_email((r.get(n) or "").strip()))
        row["email"] = (valid[0] if valid else (cands[0] if cands else ""))[:254]
        if len(valid) > 1 or (valid and others):
            stats["secondary_emails_ignored"] += max(len(valid) - 1, 0) + (others if valid else 0)
        for f in ("first_name", "last_name", "salutation", "organisation", "job_title"):
            row[f] = clean(_first(r, p[f]), LIMITS[f])
        if not row["first_name"] and not row["last_name"]:
            row["first_name"] = clean(_first(r, p["_fallback_name"]), 80)
        b = _first(r, p["birthday"])
        row["birthday"] = norm_birthday(b, us_order=p["_us_dates"])
        if b and not row["birthday"] and b.replace("0", "").strip("/.-"):
            stats["birthdays_skipped"] += 1
        row["phone"] = phone(_first(r, p["phone"]).split(" ::: ")[0])
        tags = []
        for t in _first(r, p["tags"]).split(p["_tag_sep"]):
            t = t.strip()
            if not t or t.lower() in _GOOGLE_SYSTEM_LABELS:
                continue
            tags.append(clean(t.lstrip("* "), 40))
        row["tags"] = "|".join(sorted({t.replace("|", " ") for t in tags if t})[:20])
        if not valid and row["email"]:
            row["email"] = clean(row["email"], 254)
        rows.append(row)
    if not rows:
        raise Fail(422, "csv_invalid", {"reason": "empty"})
    return rows, stats


def to_csv(rows: list[dict]) -> bytes:
    """Einheitliche CSV (UTF-8, Komma, alle Felder in Anführungszeichen) für ccm.imports.data."""
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow(COLUMNS)
    for r in rows:
        w.writerow([r.get(c, "") for c in COLUMNS])
    out = buf.getvalue().encode("utf-8")
    if len(out) > MAX_BYTES:
        raise Fail(413, "file_too_large")
    return out


def convert(data: bytes, preset: str) -> tuple[bytes, list[dict], dict]:
    """-> (einheitliche CSV, Zeilen, Statistik)"""
    if preset == "vcard":
        rows, stats = parse_vcards(data)
    else:
        rows, stats = parse_csv_preset(data, preset)
    return to_csv(rows), rows, stats
