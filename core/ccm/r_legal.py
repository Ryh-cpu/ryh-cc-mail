"""Strang Recht (199_legal.sql): Dokumentenregister mit Lebenszyklus, elektronische Annahme (click-wrap), individuelle Verträge
(AVV mit Anlagen TOM und Unterauftragsverarbeitern, Pilotvereinbarung) samt PDF, Unterauftragsverarbeiterliste, Vorfallmitteilungen,
Betreiberzugriffe, Freigabe für inhaltlichen Support-Zugriff, Betreiberkonsole Recht. Vertrag: api/fragments/legal.yaml.

Grundsätze
  * Nichts wird automatisch freigegeben, veröffentlicht, angenommen oder gegengezeichnet. Mandanten sehen nur veröffentlichte
    Versionen (RLS); Entwürfe nur Betreiber (deutlich mit Status, PDF mit ENTWURF).
  * Annahme und Unterschrift nur mit org.security (owner/admin, für eigene Rollen gesperrt) und ausdrücklicher Bestätigung der
    Vertretungsbefugnis; gespeichert werden Text-Hash, Version, Sprache, Rolle, gekürzte IP und Hash des User-Agents.
  * Betreiber: wie r_admin (404 für Nicht-Betreiber, 403 ohne MFA, Schreiben nur operator_admin mit Pflichtgrund)."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from . import db
from .app import LIMIT, Fail, audit, body_json, client_ip, ctx, need, raw_body
from .r_admin import _ip, _op
from .security import ip_prefix

router = APIRouter()

# Neue Fehlercodes dieses Strangs (HTTP-Status für Fehler aus SQL). Nur ergänzt, nie überschrieben.
LEGAL_STATUS = {"legal_not_ready": 409, "document_not_released": 409, "document_immutable": 409, "suppression_not_removable": 409}
for _k, _v in LEGAL_STATUS.items():
    db.STATUS.setdefault(_k, _v)
# Codes, die SQL mit 400 meldet und die hier ihren Vertragsstatus bekommen
LEGAL_CODES = {"invalid": 422, "conflict": 409, "invalid_state": 409, "append_only": 409}

DOC_KEY = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
VERSION = re.compile(r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")
ORG = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
LANGS = ("de", "en", "vi")
READABLE = ("published", "in_force")
DOC_STATUS = ("draft", "review", "approved", "published", "in_force", "superseded", "archived")
CONTRACT_KINDS = ("avv", "pilot_agreement")
PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
ANNEX = {"de": "Anlage", "en": "Annex", "vi": "Phụ lục"}
LIST_HEAD = {"de": ("Unterauftragsverarbeiter", "Name", "Zweck", "Datenkategorien", "Standorte", "Rechtsgrundlage", "Übermittlung", "Status"),
             "en": ("Subprocessors", "Name", "Purpose", "Data categories", "Locations", "Legal basis", "Transfer", "Status"),
             "vi": ("Bên xử lý phụ", "Tên", "Mục đích", "Loại dữ liệu", "Địa điểm", "Cơ sở pháp lý", "Chuyển giao", "Trạng thái")}


@contextmanager
def _remap():
    try:
        yield
    except Fail as e:
        if e.code in LEGAL_CODES and e.status == 400:
            raise Fail(LEGAL_CODES[e.code], e.code, e.details) from None
        raise


@contextmanager
def _tenant(org: str):
    with _remap(), db.tenant(org) as cur:
        yield cur


def _call(sql: str, args: tuple):
    with _remap(), db.system() as cur:
        cur.execute(sql, args)
        return cur.fetchone()["r"]


def _uuid(v: str) -> str:
    try:
        return str(uuid.UUID(str(v)))
    except ValueError:
        raise Fail(404, "not_found") from None


def _reason(d: dict) -> str:
    r = d.get("reason")
    if not isinstance(r, str) or not r.strip():
        raise Fail(422, "invalid", {"fields": {"reason": "required"}})
    return r


def _ua_hash(req: Request) -> bytes | None:
    ua = req.headers.get("user-agent")
    return hashlib.sha256(ua.encode("utf-8", "replace")).digest() if ua else None


def _lang(v, field: str = "language", default: str | None = None) -> str:
    v = v if v not in (None, "") else default
    if v not in LANGS:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}})
    return v


def _semver(v: str) -> tuple:
    return tuple(int(x) for x in v.split("."))


# =====================================================================================================
# PDF (reportlab, deterministisch: invariant=1; Hash im Fuß, ENTWURF-Kennzeichnung)
# =====================================================================================================
def _fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import reportlab
    if "LegalSans" in pdfmetrics.getRegisteredFontNames():
        return "LegalSans", "LegalSansBold"
    cands = [("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
             (os.path.join(os.path.dirname(reportlab.__file__), "fonts", "Vera.ttf"),
              os.path.join(os.path.dirname(reportlab.__file__), "fonts", "VeraBd.ttf"))]
    for reg, bold in cands:
        if os.path.exists(reg) and os.path.exists(bold):
            pdfmetrics.registerFont(TTFont("LegalSans", reg))
            pdfmetrics.registerFont(TTFont("LegalSansBold", bold))
            return "LegalSans", "LegalSansBold"
    return "Helvetica", "Helvetica-Bold"


def make_pdf(title: str, text: str, sha: str, ident: str, draft: bool) -> bytes:
    """Einfaches, deterministisches Layout für Markdown-Text (Überschriften, Absätze, Aufzählungen, Tabellenzeilen als Text)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfgen import canvas
    reg, bold = _fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1, pageCompression=0)
    c.setTitle(title[:200])
    c.setAuthor("RyhCC Mail")
    c.setCreator("RyhCC Mail")
    safe = ident.encode("ascii", "replace").decode()
    c.setSubject(("ENTWURF / DRAFT - " if draft else "FINAL - ") + safe)      # ASCII: im PDF lesbar (Prüfung, Tests)
    c.setKeywords("sha256:" + sha)
    w, h = A4
    left, right, top, bottom = 56, w - 56, h - 64, 64
    page = [1]
    y = [top]

    def chrome():
        c.setFont(reg, 7)
        c.setFillGray(0.35)
        c.drawString(left, 40, f"{ident} · SHA-256 {sha}"[:150])
        c.drawRightString(right, 28, f"{page[0]}")
        if draft:
            c.setFont(bold, 9)
            c.setFillColorRGB(0.75, 0.1, 0.1)
            c.drawString(left, h - 40, "ENTWURF – nicht freigegeben / DRAFT – not released")
            c.saveState()
            c.setFillGray(0.88)
            c.setFont(bold, 80)
            c.translate(w / 2, h / 2)
            c.rotate(45)
            c.drawCentredString(0, 0, "ENTWURF")
            c.restoreState()
        c.setFillGray(0)

    def newline(size: float):
        if y[0] - size * 1.35 < bottom:
            c.showPage()
            page[0] += 1
            chrome()
            y[0] = top
        y[0] -= size * 1.35

    def para(t: str, font: str, size: float, indent: float = 0, bullet: str | None = None):
        lines = simpleSplit(t, font, size, right - left - indent) or [""]
        for i, ln in enumerate(lines):
            newline(size)
            c.setFont(font, size)
            if bullet and i == 0:
                c.drawString(left + indent - 10, y[0], bullet)
            c.drawString(left + indent, y[0], ln)

    chrome()
    para(title, bold, 15)
    y[0] -= 6
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip().replace("**", "").replace("__", "")
        if not line.strip():
            y[0] -= 5
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            y[0] -= 4
            para(m.group(2), bold, {1: 14, 2: 12.5, 3: 11.5}.get(len(m.group(1)), 10.5))
            continue
        if re.match(r"^\s*-{3,}\s*$", line):
            newline(6)
            c.setLineWidth(0.4)
            c.line(left, y[0] + 3, right, y[0] + 3)
            continue
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if m:
            para(m.group(2), reg, 10, 14 + len(m.group(1)) * 4, "•")
            continue
        para(line.strip(), reg, 10)
    c.showPage()
    c.save()
    return buf.getvalue()


def _pdf_response(data: bytes, name: str) -> Response:
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# =====================================================================================================
# Vertragstext erzeugen (gemeinsam für Mandant und Betreiber)
# =====================================================================================================
def _list_md(entries: list, lang: str) -> str:
    hd = LIST_HEAD[lang]
    rows = [f"| {' | '.join(hd[1:])} |", "|" + "---|" * (len(hd) - 1)]
    for e in entries:
        cell = lambda v: (", ".join(v) if isinstance(v, list) else str(v or "")).replace("|", "/").replace("\n", " ")  # noqa: E731
        rows.append("| " + " | ".join(cell(e.get(k)) for k in ("name", "purpose", "data_categories", "locations", "legal_basis",
                                                                "transfer_mechanism", "status")) + " |")
    return "\n".join(rows)


def _s(v, field: str, mx: int, errs: dict) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str) or len(v) > mx or any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
        errs[field] = "invalid"
        return None
    return v.strip() or None


def _obj(d: dict, k: str, errs: dict) -> dict:
    v = d.get(k)
    if v is None:
        return {}
    if not isinstance(v, dict):
        errs[k] = "invalid"
        return {}
    return v


EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")


# Kundenfelder, die die Organisation selbst angeben darf (docs/legal/PLATZHALTER.md, Abschnitt 2). Alles andere (Vergütung,
# Pilotzeitraum, Gerichtsstand, Unterzeichner der Betreiberin …) pflegt der Betreiber je Organisation (contract-fields).
TENANT_FIELDS = ("org_legal_form", "org_country", "org_register", "org_tax_id", "org_representative", "org_contact",
                 "org_contact_email", "org_privacy_contact", "org_security_contact", "contract_place")
FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{1,60}$")
WORDS = {"de": {"yes": "ja", "no": "nein", "unlimited": "unbegrenzt", "members": "Mitglieder", "contacts": "Kontakte",
                "storage": "Speicher", "mails": "E-Mails/Monat"},
         "en": {"yes": "yes", "no": "no", "unlimited": "unlimited", "members": "members", "contacts": "contacts",
                "storage": "storage", "mails": "e-mails/month"},
         "vi": {"yes": "có", "no": "không", "unlimited": "không giới hạn", "members": "thành viên", "contacts": "liên hệ",
                "storage": "dung lượng", "mails": "email/tháng"}}


def _fields(d: dict, key: str, allowed: tuple | None, errs: dict) -> dict:
    v = d.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict) or len(v) > 200:
        errs[key] = "invalid"
        return {}
    out = {}
    for k, x in v.items():
        if not FIELD_KEY.match(str(k)) or (allowed is not None and k not in allowed):
            errs[f"{key}.{k}"] = "not_allowed"
        elif x is not None and (not isinstance(x, (str, int, float)) or isinstance(x, bool) or len(str(x)) > 2000):
            errs[f"{key}.{k}"] = "invalid"
        elif x is not None and str(x).strip():
            out[k] = str(x).strip()
    return out


def contract_values(src: dict, d: dict, today: str, lang: str = "de", operator: bool = False) -> dict:
    """Werte für alle Platzhalter der Vorlagen. Reihenfolge: Systemdaten < vom Betreiber gepflegte Vertragsangaben (contract-fields)
    < Angaben im Aufruf (Legal Center: controller{legal_name|org}, address{address,country}, signatory{name,role,email},
    contact{email,name}; fields{…} – Mandant nur Kundenfelder, Betreiber alle). Nichts wird erfunden: fehlt ein Wert, bleibt der
    Platzhalter offen (Vorschau markiert, Speichern → 422 mit Liste)."""
    from . import ai as AI
    errs: dict = {}
    org, sysd, w = src["org"], src.get("system") or {}, WORDS[lang]
    ctl, adr, sig, con = (_obj(d, k, errs) for k in ("controller", "address", "signatory", "contact"))
    given = _fields(d, "fields", None if operator else TENANT_FIELDS, errs)
    name = _s(ctl.get("legal_name"), "controller.legal_name", 200, errs) or _s(ctl.get("org"), "controller.org", 200, errs)
    address = _s(adr.get("address"), "address.address", 500, errs)
    country = _s(adr.get("country"), "address.country", 60, errs)
    cmail = _s(con.get("email"), "contact.email", 254, errs)
    cname = _s(con.get("name"), "contact.name", 200, errs)
    sname = _s(sig.get("name"), "signatory.name", 120, errs)
    srole = _s(sig.get("role"), "signatory.role", 120, errs)
    semail = _s(sig.get("email"), "signatory.email", 254, errs)
    for f, v in (("contact.email", cmail), ("signatory.email", semail)):
        if v and not EMAIL.match(v):
            errs[f] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    plan = sysd.get("plan") or {}
    ret = sysd.get("retention") or {}
    years = lambda v: str(v) if v else w["unlimited"]  # noqa: E731
    limits = ", ".join(f"{w[k]} {plan[f]}" if plan.get(f) is not None else f"{w[k]} {w['unlimited']}"
                       for k, f in (("members", "max_members"), ("contacts", "max_contacts"), ("mails", "monthly_cap")))
    if plan.get("storage_bytes"):
        limits += f", {w['storage']} {round(plan['storage_bytes'] / 1024 ** 3, 1):g} GB"
    special = [t for t in src.get("terms") or [] if t.get("kind") == "special_terms"]
    docs = src.get("documents") or {}
    main = docs.get(d.get("kind") or "avv") or (next(iter(docs.values())) if docs else {})
    v = {"org_id": org.get("org_id"), "org_name": org.get("legal_name"), "org_address": org.get("legal_address"),
         "org_country": org.get("country"), "org_register": org.get("legal_register"), "org_contact_email": org.get("legal_email"),
         "contract_date": today, "plan_name": src.get("plan_name"), "plan_limits": limits if plan else None,
         "doc_version": main.get("version"), "avv_version": (docs.get("avv") or {}).get("version"),
         "ai_dpa_version": AI.DPA_VERSION, "retention_trash_days": str(ret.get("trash_days") or 30),
         "retention_mail_years": years(ret.get("mail_years")), "retention_campaign_years": years(ret.get("campaign_years")),
         "tracking_mode": sysd.get("tracking_mode") or "off", "ai_enabled": w["yes"] if sysd.get("ai_enabled") else w["no"],
         "sending_domain": sysd.get("sending_domain"), "reply_to": sysd.get("reply_to"),
         "test_recipients": ", ".join(sysd.get("test_recipients") or []) or None,
         "enabled_modules": ", ".join(sorted(k for k, x in (sysd.get("features") or {}).items() if x is True)) or None,
         "special_terms_ref": "; ".join(f"{t['title']} {t['version']}" for t in special) or None,
         "special_terms_list": "; ".join(t["title"] for t in special) or None}
    v.update({k: str(x) for k, x in (src.get("fields") or {}).items() if FIELD_KEY.match(k) and x not in (None, "")})
    v.update(given)
    call = {"org_name": name, "org_address": address,
            "org_country": country, "org_contact_email": cmail, "org_contact": cname, "signatory_name": sname,
            "signatory_role": srole, "signatory_email": semail}
    v.update({k: x for k, x in call.items() if x})
    for k in ("signatory_name", "signatory_role", "signatory_email"):
        v.setdefault(k, None)
    if not v.get("org_contact") and v.get("signatory_name"):
        v["org_contact"] = v["signatory_name"] + (f" ({v['signatory_role']})" if v.get("signatory_role") else "")
    return {k: (str(x) if x is not None else None) for k, x in v.items()}


def render_contract(src: dict, kind: str, lang: str, values: dict, strict: bool = True) -> tuple[str, dict, list]:
    """Vertragstext aus den Quellen. Fehlende Werte: strict → 422 `invalid` mit `details.missing` (alle offenen Platzhalter);
    sonst (Vorschau) bleibt [name] im Text und `missing` nennt sie."""
    docs = src["documents"]
    parts = [docs[kind]["body"]]
    n = 0
    if kind == "avv":
        n += 1
        parts.append(f"# {ANNEX[lang]} {n}: {docs['tom']['title']}\n\n{docs['tom']['body']}")
        lst = src["subprocessor_list"]
        n += 1
        parts.append(f"# {ANNEX[lang]} {n}: {LIST_HEAD[lang][0]} (v{lst['list_version']})\n\n{_list_md(lst['entries'], lang)}")
    for t in src.get("terms") or []:
        n += 1
        body = t.get("body") or ""
        if t.get("has_pdf"):
            body += f"\n\n(PDF, SHA-256 {t['sha256']})"
        parts.append(f"# {ANNEX[lang]} {n}: {t['title']} ({t['version']})\n\n{body.strip()}")
    text = "\n\n---\n\n".join(p.strip() for p in parts) + "\n"
    missing = sorted({m.group(1) for m in PLACEHOLDER.finditer(text)} - {k for k, x in values.items() if x and x.strip()}
                     | {k for k in ("signatory_name",) if not (values.get(k) or "").strip()})
    if missing and strict:
        raise Fail(422, "invalid", {"fields": {k: "required" for k in missing}, "missing": missing})
    text = PLACEHOLDER.sub(lambda m: values.get(m.group(1)) or f"[{m.group(1)}]", text)
    refs = {"documents": {k: {x: v[x] for x in ("document_id", "version", "language", "sha256", "status")} for k, v in docs.items()},
            "terms": [{x: t[x] for x in ("term_id", "title", "version", "sha256", "status")} for t in src.get("terms") or []]}
    if kind == "avv":
        refs["subprocessor_list"] = {"list_version": src["subprocessor_list"]["list_version"],
                                     "sha256": src["subprocessor_list"]["sha256"]}
    return text, refs, missing


def _is_preview(refs: dict) -> bool:
    return any(v["status"] not in READABLE for v in refs["documents"].values()) or \
        any(t["status"] not in READABLE for t in refs["terms"])


def signer(d: dict) -> dict:
    """Unterzeichnende Person wie im Legal Center: signatory{name, role, email, authorised}. authorised = ausdrückliche
    Bestätigung der Vertretungsbefugnis (Pflicht)."""
    errs: dict = {}
    sg = _obj(d, "signatory", errs)
    name = _s(sg.get("name"), "signatory.name", 120, errs)
    role = _s(sg.get("role"), "signatory.role", 120, errs)
    email = _s(sg.get("email"), "signatory.email", 254, errs)
    if not errs:
        if not name or len(name) < 2:
            errs["signatory.name"] = "required"
        if not role:
            errs["signatory.role"] = "required"
        if email and not EMAIL.match(email):
            errs["signatory.email"] = "invalid"
        if sg.get("authorised") is not True:
            errs["signatory.authorised"] = "required"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return {"name": name, "role": role, "email": email}


# =====================================================================================================
# Mandant: Dokumente, Status, Annahme
# =====================================================================================================
DOC_COLS = "document_id, doc_key, version, language, title, sha256, status, valid_from, replaces, published_at, in_force_at"


def _current_docs(cur, lang: str | None) -> list[dict]:
    cur.execute(f"SELECT {DOC_COLS} FROM ccm.legal_documents WHERE status IN ('published','in_force')"
                + (" AND language = %s" if lang else ""), (lang,) if lang else ())
    best: dict = {}
    for r in cur.fetchall():
        k = (r["doc_key"], r["language"])
        if k not in best or _semver(r["version"]) > _semver(best[k]["version"]):
            best[k] = r
    return sorted(best.values(), key=lambda r: (r["doc_key"], r["language"]))


@router.get("/api/legal/documents")
def legal_documents(req: Request, language: str = ""):
    c = ctx(req)
    lang = _lang(language) if language else None
    with _tenant(c["org_id"]) as cur:
        docs = _current_docs(cur, lang)
        cur.execute("SELECT doc_key, requirement FROM ccm.legal_requirements WHERE active")
        req_ = {r["doc_key"]: r["requirement"] for r in cur.fetchall()}
        cur.execute("SELECT doc_key, version, language FROM ccm.legal_acceptances")
        acc = {(r["doc_key"], r["version"], r["language"]) for r in cur.fetchall()}
    for d in docs:
        d["required"] = req_.get(d["doc_key"])
        d["accepted"] = (d["doc_key"], d["version"], d["language"]) in acc
        d["ui_key"] = UI_KEY.get(d["doc_key"])
        d["released_at"] = d["published_at"]
    return {"items": docs, "next_cursor": None}


# Zuordnung zum Katalog des Legal Centers (Lovable, src/lib/legal.ts). tom ist Anlage zu dpa (kein eigener Schlüssel).
UI_KEY = {"agb": "terms", "datenschutz": "privacy", "avv": "dpa", "tom": "dpa", "security_policy": "security",
          "subprocessors": "subprocessors", "anti_spam": "sending", "aup": "sending", "ai_terms": "ai"}
UI_ORDER = ("terms", "privacy", "dpa", "security", "subprocessors", "sending", "ai")
UI_PRIMARY = {"terms": "agb", "privacy": "datenschutz", "dpa": "avv", "security": "security_policy",
              "subprocessors": "subprocessors", "sending": "anti_spam", "ai": "ai_terms"}
UI_REQUIRED = ("terms", "privacy", "dpa")


@router.get("/api/legal/catalog")
def legal_catalog(req: Request, language: str = ""):
    """Katalog für das Legal Center: je Schlüssel status released|not_released, version, released_at. Der feine Lebenszyklus
    ist nur in der Betreiber-API sichtbar; nicht veröffentlichte Versionen erscheinen hier als not_released."""
    c = ctx(req)
    lang = _lang(language, default="de")
    with _tenant(c["org_id"]) as cur:
        docs = _current_docs(cur, None)
        cur.execute("SELECT doc_key, version, language FROM ccm.legal_acceptances")
        acc = {(r["doc_key"], r["version"], r["language"]) for r in cur.fetchall()}
        cur.execute("SELECT max(list_version) AS v, max(published_at) AS at FROM ccm.legal_subprocessor_lists")
        lst = cur.fetchone()
        cur.execute("SELECT kind, status FROM ccm.legal_contracts WHERE kind = 'avv' AND status IN ('signed_customer','countersigned')")
        avv = {r["status"] for r in cur.fetchall()}
    items = []
    for key in UI_ORDER:
        members = [d for d in docs if UI_KEY.get(d["doc_key"]) == key]
        main = [d for d in members if d["doc_key"] == UI_PRIMARY[key]] or members
        pick = next((d for d in main if d["language"] == lang), None) or (main[0] if main else None)
        it = {"ui_key": key, "doc_key": UI_PRIMARY[key], "status": "released" if pick else "not_released",
              "version": pick["version"] if pick else None, "released_at": pick["published_at"] if pick else None,
              "language": pick["language"] if pick else None, "title": pick["title"] if pick else None,
              "sha256": pick["sha256"] if pick else None, "required": key in UI_REQUIRED,
              "accepted": bool(pick) and (pick["doc_key"], pick["version"], pick["language"]) in acc,
              "documents": [{x: d[x] for x in ("doc_key", "version", "language", "title", "sha256", "published_at")}
                            for d in members]}
        if key == "dpa":
            it["accepted"] = "countersigned" in avv or "signed_customer" in avv
            it["contract_status"] = "countersigned" if "countersigned" in avv else ("signed_customer" if avv else None)
        if key == "subprocessors":
            it["list_version"] = lst["v"]
            it["list_published_at"] = lst["at"]
        items.append(it)
    return {"items": items, "language": lang}


@router.get("/api/legal/history")
def legal_history(req: Request, doc_key: str = "", language: str = ""):
    """Versionshistorie (Schlüssel history im Legal Center): alle veröffentlichten Versionen je Dokument, neueste zuerst."""
    c = ctx(req)
    if doc_key and not DOC_KEY.match(doc_key):
        raise Fail(422, "invalid", {"fields": {"doc_key": "invalid"}})
    lang = _lang(language) if language else None
    where, args = ["published_at IS NOT NULL"], []
    if doc_key:
        where.append("doc_key = %s")
        args.append(doc_key)
    if lang:
        where.append("language = %s")
        args.append(lang)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {DOC_COLS}, superseded_at, archived_at FROM ccm.legal_documents WHERE {' AND '.join(where)}", args)
        rows = cur.fetchall()
    rows.sort(key=lambda r: (r["doc_key"], r["language"], tuple(-x for x in _semver(r["version"]))))
    for r in rows:
        r["ui_key"] = UI_KEY.get(r["doc_key"])
        r["released_at"] = r["published_at"]
    return {"items": rows, "next_cursor": None}


def _pick_doc(cur, doc_key: str, language: str, version: str) -> dict:
    if not DOC_KEY.match(doc_key):
        raise Fail(404, "not_found")
    lang = _lang(language) if language else None
    if version and not VERSION.match(version):
        raise Fail(422, "invalid", {"fields": {"version": "invalid"}})
    where, args = ["doc_key = %s"], [doc_key]
    if lang:
        where.append("language = %s")
        args.append(lang)
    if version:
        where.append("version = %s")
        args.append(version)
    else:
        where.append("status IN ('published','in_force')")
    cur.execute(f"SELECT {DOC_COLS}, body_markdown FROM ccm.legal_documents WHERE {' AND '.join(where)}", args)
    rows = cur.fetchall()
    if not rows:
        raise Fail(404, "not_found")
    rows.sort(key=lambda r: (r["language"] == (lang or "de"), _semver(r["version"])), reverse=True)
    return rows[0]


@router.get("/api/legal/documents/{doc_key}")
def legal_document(req: Request, doc_key: str, language: str = "", version: str = ""):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        d = _pick_doc(cur, doc_key, language, version)
        cur.execute("SELECT accepted_at FROM ccm.legal_acceptances WHERE doc_key = %s AND version = %s AND language = %s",
                    (d["doc_key"], d["version"], d["language"]))
        a = cur.fetchone()
    d["accepted_at"] = a["accepted_at"] if a else None
    return d


@router.get("/api/legal/documents/{doc_key}/pdf")
def legal_document_pdf(req: Request, doc_key: str, language: str = "", version: str = ""):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        d = _pick_doc(cur, doc_key, language, version)
    pdf = make_pdf(d["title"], d["body_markdown"], d["sha256"], f"{d['doc_key']} {d['version']} ({d['language']})", False)
    return _pdf_response(pdf, f"{d['doc_key']}-{d['version']}-{d['language']}.pdf")


# ---------------------------------------------------------------- Öffentliche Rechtstexte (ab 2.13.0, ohne Anmeldung)
# Nur diese Dokumente sind öffentlich bestimmt; AVV, TOM, Pilotvereinbarung, Sonderbedingungen und Löschkonzept erhalten
# Organisationen nach Anmeldung (Vertragsweg). Immer nur veröffentlichte Fassungen (RLS app_published).
PUBLIC_DOCS = ("impressum", "datenschutz", "agb", "subscription_terms", "aup", "anti_spam", "abuse_reporting",
               "security_policy", "subprocessors", "ai_terms", "sla")


def _public_doc(req: Request, doc_key: str, language: str) -> dict:
    LIMIT.check(f"public_legal:{ip_prefix(client_ip(req))}", 120, 60)
    if doc_key not in PUBLIC_DOCS:
        raise Fail(404, "not_found")
    with _remap(), db.system() as cur:
        return _pick_doc(cur, doc_key, language, "")


def _public_cache(resp: Response) -> None:
    resp.headers["Cache-Control"] = "public, max-age=300"


@router.get("/api/public/legal")
def public_legal_list(req: Request, response: Response, language: str = ""):
    LIMIT.check(f"public_legal:{ip_prefix(client_ip(req))}", 120, 60)
    lang = _lang(language) if language else None
    with _remap(), db.system() as cur:
        docs = [d for d in _current_docs(cur, lang) if d["doc_key"] in PUBLIC_DOCS]
    _public_cache(response)
    return {"items": [{k: d[k] for k in ("doc_key", "version", "language", "title", "sha256", "valid_from", "published_at")}
                      for d in docs], "next_cursor": None}


@router.get("/api/public/legal/{doc_key}")
def public_legal_document(req: Request, response: Response, doc_key: str, language: str = ""):
    d = _public_doc(req, doc_key, language)
    _public_cache(response)
    return {k: d[k] for k in ("doc_key", "version", "language", "title", "sha256", "valid_from", "published_at", "body_markdown")}


@router.get("/api/public/legal/{doc_key}/pdf")
def public_legal_pdf(req: Request, doc_key: str, language: str = ""):
    d = _public_doc(req, doc_key, language)
    pdf = make_pdf(d["title"], d["body_markdown"], d["sha256"], f"{d['doc_key']} {d['version']} ({d['language']})", False)
    r = _pdf_response(pdf, f"{d['doc_key']}-{d['version']}-{d['language']}.pdf")
    _public_cache(r)
    return r


@router.get("/api/legal/status")
def legal_status(req: Request):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.legal_status(%s) AS r", (c["org_id"],))
        st = cur.fetchone()["r"]
        cur.execute("SELECT sending_mode, marketing_enabled FROM ccm.orgs WHERE org_id = %s", (c["org_id"],))
        o = cur.fetchone()
    st.update(o)
    return st


ACC_COLS = ("acceptance_id, doc_key, version, language, sha256, method, signer_role, authority_confirmed, signatory_title, "
            "signatory_name, signatory_email, user_id, accepted_at")


@router.get("/api/legal/acceptances")
def legal_acceptances(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {ACC_COLS} FROM ccm.legal_acceptances ORDER BY accepted_at DESC, acceptance_id LIMIT 500")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/legal/acceptances")
def legal_accept(req: Request, raw: bytes = Depends(raw_body)):
    """Annahme (click-wrap) bzw. Kenntnisnahme der Unterauftragsverarbeiterliste. Idempotent: gleiche Version → 200."""
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 20_000)
    sg = signer(d)
    key, version, sha = d.get("doc_key"), d.get("version"), d.get("sha256")
    if key is None and d.get("ui_key") in UI_PRIMARY:
        key = UI_PRIMARY[d["ui_key"]]
    if not isinstance(key, str) or not DOC_KEY.match(key):
        raise Fail(422, "invalid", {"fields": {"doc_key": "invalid"}})
    if key in CONTRACT_KINDS:     # AVV/Pilotvereinbarung werden als Vertrag unterzeichnet (/api/legal/contracts)
        raise Fail(422, "invalid", {"fields": {"doc_key": "contract_required"}})
    if not isinstance(version, str) or not 1 <= len(version) <= 20:
        raise Fail(422, "invalid", {"fields": {"version": "invalid"}})
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise Fail(422, "invalid", {"fields": {"sha256": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        if key == "subprocessor_list":
            lang, method = None, "acknowledgement"
            if not version.isdigit():
                raise Fail(422, "invalid", {"fields": {"version": "invalid"}})
            cur.execute("SELECT sha256 FROM ccm.legal_subprocessor_lists WHERE list_version = %s", (int(version),))
            cur_doc = cur.fetchone()
            cur.execute("SELECT max(list_version) AS v FROM ccm.legal_subprocessor_lists")
            latest = cur.fetchone()["v"]
            if not cur_doc or latest != int(version):
                raise Fail(409, "document_not_released", {"doc_key": key, "latest": latest})
        else:
            lang, method = _lang(d.get("language")), "click_wrap"
            cur.execute("SELECT sha256 FROM ccm.legal_documents WHERE doc_key = %s AND version = %s AND language = %s "
                        "AND status IN ('published','in_force')", (key, version, lang))
            cur_doc = cur.fetchone()
            if not cur_doc:
                raise Fail(409, "document_not_released", {"doc_key": key, "version": version, "language": lang})
        if cur_doc["sha256"] != sha:
            raise Fail(409, "version_conflict", {"sha256": cur_doc["sha256"]})
        cur.execute(f"SELECT {ACC_COLS} FROM ccm.legal_acceptances WHERE doc_key = %s AND version = %s "
                    "AND coalesce(language, '-') = coalesce(%s, '-')", (key, version, lang))
        old = cur.fetchone()
        if old:
            return JSONResponse(json.loads(json.dumps(old, default=str)), status_code=200)
        cur.execute(f"""INSERT INTO ccm.legal_acceptances(org_id, user_id, doc_key, version, language, sha256, method, signer_role,
                                                         authority_confirmed, signatory_title, signatory_name, signatory_email,
                                                         ip_prefix, ua_hash)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,true,%s,%s,%s,%s,%s) RETURNING {ACC_COLS}""",
                    (c["org_id"], c["user_id"], key, version, lang, sha, method, c["role"], sg["role"], sg["name"], sg["email"],
                     ip_prefix(client_ip(req)), _ua_hash(req)))
        row = cur.fetchone()
        audit(cur, c, "legal.accepted", "legal_document", key, {"version": version, "language": lang, "method": method}, req)
    return JSONResponse(json.loads(json.dumps(row, default=str)), status_code=201)


@router.get("/api/legal/subprocessors")
def legal_subprocessors(req: Request):
    c = ctx(req)
    with _tenant(c["org_id"]) as cur:
        cur.execute("""SELECT list_version, snapshot, sha256, valid_from, published_at FROM ccm.legal_subprocessor_lists
                        ORDER BY list_version DESC LIMIT 1""")
        r = cur.fetchone()
        ack = None
        if r:
            cur.execute("SELECT accepted_at FROM ccm.legal_acceptances WHERE doc_key = 'subprocessor_list' AND version = %s",
                        (str(r["list_version"]),))
            a = cur.fetchone()
            ack = a["accepted_at"] if a else None
    if not r:
        return {"list_version": None, "sha256": None, "valid_from": None, "published_at": None, "items": [], "acknowledged_at": None}
    return {"list_version": r["list_version"], "sha256": r["sha256"], "valid_from": r["valid_from"], "published_at": r["published_at"],
            "items": r["snapshot"], "acknowledged_at": ack}


# =====================================================================================================
# Mandant: Verträge
# =====================================================================================================
CON_COLS = ("contract_id, org_id, kind, language, documents, sha256, preview, status, signatory_name, signatory_title, signatory_email, "
            "created_by, created_at, customer_signed_at, countersigned_by, countersigned_at, terminated_at, termination_reason")


def _contract(cur, contract_id: str, text: bool = False) -> dict:
    cur.execute(f"SELECT {CON_COLS}{', rendered_text' if text else ''} FROM ccm.legal_contracts WHERE contract_id = %s",
                (_uuid(contract_id),))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.get("/api/legal/contracts")
def legal_contracts(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {CON_COLS} FROM ccm.legal_contracts ORDER BY created_at DESC LIMIT 200")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/legal/contracts")
def legal_contract_create(req: Request, raw: bytes = Depends(raw_body)):
    """Vertragsentwurf aus veröffentlichten Versionen + Stammdaten. Gleicher Text wie ein offener Entwurf → 200 (Idempotenz)."""
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 20_000)
    kind = d.get("kind")
    if kind not in CONTRACT_KINDS:
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    lang = _lang(d.get("language"))
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.legal_contract_sources(%s,%s,%s) AS r", (c["org_id"], kind, lang))
        src = cur.fetchone()["r"]
        v = contract_values(src, d, datetime.now(timezone.utc).date().isoformat(), lang)
        text, refs, _ = render_contract(src, kind, lang, v)
        sha = hashlib.sha256(text.encode()).hexdigest()
        cur.execute(f"SELECT {CON_COLS} FROM ccm.legal_contracts WHERE kind = %s AND status = 'draft' AND sha256 = %s AND NOT preview",
                    (kind, sha))
        old = cur.fetchone()
        if old:
            return JSONResponse(json.loads(json.dumps(old, default=str)), status_code=200)
        cur.execute("UPDATE ccm.legal_contracts SET status = 'superseded' WHERE kind = %s AND status = 'draft'", (kind,))
        cur.execute(f"""INSERT INTO ccm.legal_contracts(org_id, kind, language, documents, rendered_text, sha256, signatory_name,
                                                       signatory_title, signatory_email, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {CON_COLS}""",
                    (c["org_id"], kind, lang, json.dumps(refs), text, sha, v["signatory_name"], v["signatory_role"],
                     v["signatory_email"], f"user:{c['user_id']}"))
        row = cur.fetchone()
        audit(cur, c, "legal.contract_drafted", "legal_contract", str(row["contract_id"]), {"kind": kind, "language": lang}, req)
    return JSONResponse(json.loads(json.dumps(row, default=str)), status_code=201)


@router.post("/api/legal/contracts/preview")
def legal_contract_preview(req: Request, raw: bytes = Depends(raw_body)):
    """Individuelle Vorschau (z. B. AVV) ohne Speichern – immer Entwurf. Fehlende Angaben werden als Liste gemeldet und im Text
    markiert; gespeichert und unterzeichnet wird nur über POST /api/legal/contracts und .../sign."""
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 20_000)
    kind = d.get("kind", "avv")
    if kind not in CONTRACT_KINDS:
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    lang = _lang(d.get("language"), default="de")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.legal_contract_sources(%s,%s,%s) AS r", (c["org_id"], kind, lang))
        src = cur.fetchone()["r"]
    v = contract_values(src, d, datetime.now(timezone.utc).date().isoformat(), lang)
    text, refs, missing = render_contract(src, kind, lang, v, strict=False)
    return {"kind": kind, "language": lang, "draft": True, "missing": missing, "rendered_text": text,
            "sha256": hashlib.sha256(text.encode()).hexdigest(), "documents": refs}


@router.get("/api/legal/contracts/{contract_id}")
def legal_contract(req: Request, contract_id: str):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        return _contract(cur, contract_id, True)


@router.post("/api/legal/contracts/{contract_id}/sign")
def legal_contract_sign(req: Request, contract_id: str, raw: bytes = Depends(raw_body)):
    """Unterschrift der Organisation (elektronisch, click-wrap). Danach wartet der Vertrag auf die Gegenzeichnung durch den
    Betreiber – die erfolgt nie automatisch."""
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 20_000)
    sg = signer(d)
    with _tenant(c["org_id"]) as cur:
        k = _contract(cur, contract_id)
        if k["status"] != "draft":
            raise Fail(409, "invalid_state", {"status": k["status"]})
        if d.get("sha256") != k["sha256"]:
            raise Fail(409, "version_conflict", {"sha256": k["sha256"]})
        if sg["name"].casefold() != k["signatory_name"].casefold():
            raise Fail(422, "invalid", {"fields": {"signatory.name": "mismatch"}})
        cur.execute("SELECT ccm.legal_contract_current(%s) AS r", (k["contract_id"],))
        cu = cur.fetchone()["r"]
        if not cu["current"]:
            raise Fail(409, "document_not_released", {"outdated": cu["outdated"], "preview": cu["preview"]})
        cur.execute(f"""UPDATE ccm.legal_contracts SET status = 'signed_customer', customer_signed_by = %s, customer_signed_at = now(),
                               customer_ip = %s, customer_ua_hash = %s, signatory_title = %s,
                               signatory_email = coalesce(%s, signatory_email)
                         WHERE contract_id = %s RETURNING {CON_COLS}""",
                    (c["user_id"], ip_prefix(client_ip(req)), _ua_hash(req), sg["role"], sg["email"], k["contract_id"]))
        row = cur.fetchone()
        audit(cur, c, "legal.contract_signed", "legal_contract", str(k["contract_id"]), {"kind": k["kind"], "role": c["role"]}, req)
    return row


def _contract_pdf(k: dict) -> Response:
    draft = k["status"] in ("draft", "superseded") or k["preview"] or \
        any(v.get("status") not in READABLE for v in (k["documents"].get("documents") or {}).values())
    title = {"avv": "Auftragsverarbeitungsvertrag / Data Processing Agreement",
             "pilot_agreement": "Pilotvereinbarung / Pilot Agreement"}[k["kind"]]
    pdf = make_pdf(title, k["rendered_text"], k["sha256"], f"Vertrag {k['contract_id']} · {k['status']}", draft)
    return _pdf_response(pdf, f"{k['kind']}-{k['contract_id']}.pdf")


@router.get("/api/legal/contracts/{contract_id}/pdf")
def legal_contract_pdf(req: Request, contract_id: str):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        k = _contract(cur, contract_id, True)
    return _contract_pdf(k)


TERM_COLS = "term_id, kind, applies_to, title, version, sha256, status, (pdf IS NOT NULL) AS has_pdf, body_markdown, published_at"


@router.get("/api/legal/terms")
def legal_terms(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {TERM_COLS} FROM ccm.legal_org_terms ORDER BY created_at DESC")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.get("/api/legal/terms/{term_id}/pdf")
def legal_term_pdf(req: Request, term_id: str):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT pdf, kind, version FROM ccm.legal_org_terms WHERE term_id = %s", (_uuid(term_id),))
        r = cur.fetchone()
    if not r or r["pdf"] is None:
        raise Fail(404, "not_found")
    return _pdf_response(bytes(r["pdf"]), f"{r['kind']}-{r['version']}.pdf")


# =====================================================================================================
# Mandant: Vorfälle, Betreiberzugriffe, Support-Zugriff
# =====================================================================================================
@router.get("/api/legal/incidents")
def legal_incidents(req: Request):
    c = ctx(req)
    need(c, "org.audit")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.legal_incident_notices(%s) AS r", (c["org_id"],))
        return {"items": cur.fetchone()["r"], "next_cursor": None}


@router.get("/api/legal/operator-access")
def legal_operator_access(req: Request, before: int | None = None, limit: int = 50):
    c = ctx(req)
    need(c, "org.audit")
    n = max(1, min(int(limit or 50), 100))
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.legal_operator_access(%s,%s,%s) AS r", (c["org_id"], before, n))
        items = cur.fetchone()["r"]
        cur.execute("SELECT ccm.support_content_access_allowed(%s) AS a", (c["org_id"],))
        allowed = cur.fetchone()["a"]
    more = len(items) > n
    items = items[:n]
    return {"items": items, "next_cursor": str(items[-1]["id"]) if more and items else None, "support_content_access": allowed}


GRANT_COLS = "grant_id, scope, reason, granted_by, granted_at, valid_until, revoked_by, revoked_at"


def _support_view(cur) -> dict:
    cur.execute(f"SELECT {GRANT_COLS} FROM ccm.support_access_grants ORDER BY granted_at DESC LIMIT 20")
    hist = cur.fetchall()
    now = datetime.now(timezone.utc)
    active = next((g for g in hist if g["revoked_at"] is None and g["valid_until"] > now), None)
    return {"active": active, "history": hist}


@router.get("/api/legal/support-access")
def legal_support_access(req: Request):
    c = ctx(req)
    need(c, "org.security")
    with _tenant(c["org_id"]) as cur:
        return _support_view(cur)


@router.put("/api/legal/support-access")
def legal_support_access_put(req: Request, raw: bytes = Depends(raw_body)):
    """Zustimmung zu befristetem inhaltlichem Support-Zugriff (höchstens 7 Tage) erteilen oder widerrufen."""
    c = ctx(req)
    need(c, "org.security")
    d = body_json(raw, 20_000)
    if not isinstance(d.get("enabled"), bool):
        raise Fail(422, "invalid", {"fields": {"enabled": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        cur.execute("UPDATE ccm.support_access_grants SET revoked_by = %s, revoked_at = now() WHERE revoked_at IS NULL AND valid_until > now()",
                    (c["user_id"],))
        revoked = cur.rowcount
        if d["enabled"]:
            hours = d.get("hours", 24)
            reason = d.get("reason")
            errs = {}
            if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= 168:
                errs["hours"] = "invalid"
            if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 500:
                errs["reason"] = "required" if not reason else "invalid"
            if errs:
                raise Fail(422, "invalid", {"fields": errs})
            cur.execute("""INSERT INTO ccm.support_access_grants(org_id, reason, granted_by, valid_until)
                           VALUES (%s,%s,%s, now() + make_interval(hours => %s))""", (c["org_id"], reason.strip(), c["user_id"], hours))
            audit(cur, c, "legal.support_access_granted", "org", c["org_id"], {"hours": hours}, req)
        elif revoked:
            audit(cur, c, "legal.support_access_revoked", "org", c["org_id"], None, req)
        return _support_view(cur)


# =====================================================================================================
# Betreiber
# =====================================================================================================
@router.get("/api/admin/legal/documents")
def admin_legal_documents(req: Request, status: str = "", doc_key: str = ""):
    th, _ = _op(req)
    if status and status not in DOC_STATUS:
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    if doc_key and not DOC_KEY.match(doc_key):
        raise Fail(422, "invalid", {"fields": {"doc_key": "invalid"}})
    items = _call("SELECT ccm.admin_legal_documents(%s,%s,%s,%s) AS r", (th, status or None, doc_key or None, _ip(req)))
    return {"items": items, "next_cursor": None}


@router.post("/api/admin/legal/documents/import")
def admin_legal_import(req: Request, raw: bytes = Depends(raw_body)):
    """Markdown mit Frontmatter (docs/legal/<sprache>/<doc_key>.md) importieren. Immer draft; gleicher Hash → unverändert."""
    th, _ = _op(req, True)
    d = body_json(raw, 8_000_000)
    reason = _reason(d)
    docs = d.get("documents")
    if not isinstance(docs, list) or not 1 <= len(docs) <= 50 or \
            not all(isinstance(x, dict) and isinstance(x.get("content"), str) and len(x["content"]) <= 320_000 for x in docs):
        raise Fail(422, "invalid", {"fields": {"documents": "invalid"}})
    items = _call("SELECT ccm.admin_legal_import(%s,%s,%s,%s) AS r", (th, [x["content"] for x in docs], reason, _ip(req)))
    return {"items": items, "next_cursor": None}


@router.get("/api/admin/legal/documents/{document_id}")
def admin_legal_document(req: Request, document_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_document(%s,%s,%s) AS r", (th, _uuid(document_id), _ip(req)))


@router.post("/api/admin/legal/documents/{document_id}/status")
def admin_legal_document_status(req: Request, document_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    st = d.get("status")
    if st not in DOC_STATUS:
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    return _call("SELECT ccm.admin_legal_document_status(%s,%s,%s,%s,%s,%s) AS r",
                 (th, _uuid(document_id), st, reason, d.get("confirm"), _ip(req)))


@router.get("/api/admin/legal/documents/{document_id}/pdf")
def admin_legal_document_pdf(req: Request, document_id: str):
    th, _ = _op(req)
    x = _call("SELECT ccm.admin_legal_document(%s,%s,%s) AS r", (th, _uuid(document_id), _ip(req)))
    draft = x["status"] not in ("published", "in_force", "superseded", "archived")
    pdf = make_pdf(x["title"], x["body_markdown"], x["sha256"], f"{x['doc_key']} {x['version']} ({x['language']}) · {x['status']}", draft)
    return _pdf_response(pdf, f"{x['doc_key']}-{x['version']}-{x['language']}.pdf")


@router.get("/api/admin/legal/orgs")
def admin_legal_orgs(req: Request):
    th, _ = _op(req)
    return {"items": _call("SELECT ccm.admin_legal_orgs(%s,%s) AS r", (th, _ip(req))), "next_cursor": None}


def _org(org_id: str) -> str:
    if not ORG.match(org_id):
        raise Fail(404, "not_found")
    return org_id


@router.get("/api/admin/legal/orgs/{org_id}")
def admin_legal_org(req: Request, org_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_org(%s,%s,%s) AS r", (th, _org(org_id), _ip(req)))


@router.post("/api/admin/legal/orgs/{org_id}/contracts", status_code=201)
def admin_legal_contract_create(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    """Vertragsentwurf vorbereiten (z. B. AVV/Pilotvereinbarung für einen Piloten). allow_unpublished: aus Entwürfen
    (Vorschau, ENTWURF im PDF, nicht unterzeichenbar). Unterzeichnet wird nur durch die Organisation selbst."""
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    kind = d.get("kind")
    if kind not in CONTRACT_KINDS:
        raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
    lang = _lang(d.get("language"))
    unpub = d.get("allow_unpublished", False)
    if not isinstance(unpub, bool):
        raise Fail(422, "invalid", {"fields": {"allow_unpublished": "invalid"}})
    org = _org(org_id)
    src = _call("SELECT ccm.admin_legal_contract_sources(%s,%s,%s,%s,%s,%s) AS r", (th, org, kind, lang, unpub, _ip(req)))
    v = contract_values(src, d, datetime.now(timezone.utc).date().isoformat(), lang, operator=True)
    text, refs, _ = render_contract(src, kind, lang, v)
    sig = v["signatory_name"]
    sha = hashlib.sha256(text.encode()).hexdigest()
    return _call("SELECT ccm.admin_legal_contract_insert(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                 (th, org, kind, lang, json.dumps(refs), text, sha, sig, _is_preview(refs), reason, _ip(req)))


@router.post("/api/admin/legal/orgs/{org_id}/terms", status_code=201)
def admin_legal_term_create(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    """Individuelle Bedingung/Anlage (Text und/oder PDF bis 5 MB, base64). Immer draft; Lebenszyklus wie Dokumente."""
    th, _ = _op(req, True)
    d = body_json(raw, 7_500_000)
    reason = _reason(d)
    errs = {}
    if d.get("kind") not in ("pilot_terms", "special_terms", "annex"):
        errs["kind"] = "invalid"
    if d.get("applies_to", "any") not in ("avv", "pilot_agreement", "any"):
        errs["applies_to"] = "invalid"
    if not isinstance(d.get("title"), str) or not 1 <= len(d["title"].strip()) <= 200:
        errs["title"] = "invalid"
    if not isinstance(d.get("version"), str) or not VERSION.match(d["version"]):
        errs["version"] = "invalid"
    body = d.get("body_markdown")
    if body is not None and (not isinstance(body, str) or len(body) > 200_000):
        errs["body_markdown"] = "invalid"
    pdf = None
    if d.get("pdf_base64") is not None:
        try:
            pdf = base64.b64decode(str(d["pdf_base64"]), validate=True)
        except ValueError:
            pdf = b""
        if not pdf.startswith(b"%PDF-"):
            errs["pdf_base64"] = "invalid"
        elif len(pdf) > 5 * 1024 * 1024:
            raise Fail(413, "file_too_large")
    if not body and pdf is None:
        errs.setdefault("body_markdown", "required")
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    payload = {k: d.get(k) for k in ("kind", "applies_to", "title", "version", "body_markdown")}
    return _call("SELECT ccm.admin_legal_term_create(%s,%s,%s,%s,%s,%s) AS r",
                 (th, _org(org_id), json.dumps(payload), pdf, reason, _ip(req)))


@router.post("/api/admin/legal/terms/{term_id}/status")
def admin_legal_term_status(req: Request, term_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    if d.get("status") not in DOC_STATUS:
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    return _call("SELECT ccm.admin_legal_term_status(%s,%s,%s,%s,%s,%s) AS r",
                 (th, _uuid(term_id), d["status"], reason, d.get("confirm"), _ip(req)))


@router.get("/api/admin/legal/contracts")
def admin_legal_contracts(req: Request, org_id: str = "", status: str = ""):
    th, _ = _op(req)
    if org_id and not ORG.match(org_id):
        raise Fail(422, "invalid", {"fields": {"org_id": "invalid"}})
    if status and status not in ("draft", "signed_customer", "countersigned", "terminated", "superseded"):
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    items = _call("SELECT ccm.admin_legal_contracts(%s,%s,%s,%s) AS r", (th, org_id or None, status or None, _ip(req)))
    return {"items": items, "next_cursor": None}


@router.get("/api/admin/legal/contracts/{contract_id}")
def admin_legal_contract(req: Request, contract_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_contract(%s,%s,%s) AS r", (th, _uuid(contract_id), _ip(req)))


@router.post("/api/admin/legal/contracts/{contract_id}/countersign")
def admin_legal_countersign(req: Request, contract_id: str, raw: bytes = Depends(raw_body)):
    """Gegenzeichnung – nur ausdrücklich: operator_admin, Pflichtgrund, Name, confirm = 'COUNTERSIGN <contract_id>'."""
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_countersign(%s,%s,%s,%s,%s,%s) AS r",
                 (th, _uuid(contract_id), d.get("signatory_name"), d.get("confirm"), reason, _ip(req)))


@router.post("/api/admin/legal/contracts/{contract_id}/terminate")
def admin_legal_terminate(req: Request, contract_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_terminate(%s,%s,%s,%s) AS r", (th, _uuid(contract_id), reason, _ip(req)))


@router.get("/api/admin/legal/contracts/{contract_id}/pdf")
def admin_legal_contract_pdf(req: Request, contract_id: str):
    th, _ = _op(req)
    k = _call("SELECT ccm.admin_legal_contract(%s,%s,%s) AS r", (th, _uuid(contract_id), _ip(req)))
    return _contract_pdf(k)


@router.get("/api/admin/legal/subprocessors")
def admin_legal_subprocessors(req: Request):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_subprocessors(%s,%s) AS r", (th, _ip(req)))


SP_FIELDS = ("name", "purpose", "data_categories", "locations", "legal_basis", "transfer_mechanism", "status", "valid_from")


def _sp_payload(d: dict, create: bool) -> dict:
    errs, out = {}, {}
    for k in SP_FIELDS:
        if k not in d:
            if create and k in ("name", "purpose"):
                errs[k] = "required"
            continue
        v = d[k]
        if k in ("name", "purpose"):
            ok = isinstance(v, str) and 1 <= len(v.strip()) <= (200 if k == "name" else 1000)
        elif k in ("data_categories", "locations"):
            ok = isinstance(v, list) and len(v) <= 30 and all(isinstance(x, str) and 1 <= len(x) <= 100 for x in v)
        elif k in ("legal_basis", "transfer_mechanism"):
            ok = v is None or (isinstance(v, str) and len(v) <= 500)
        elif k == "status":
            ok = v in ("active", "planned", "disabled")
        else:
            ok = v is None or (isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) is not None)
        if not ok:
            errs[k] = "invalid"
        out[k] = v
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


@router.post("/api/admin/legal/subprocessors", status_code=201)
def admin_legal_subprocessor_create(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 50_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_subprocessor_put(%s,NULL,%s,%s,%s) AS r",
                 (th, json.dumps(_sp_payload(d, True)), reason, _ip(req)))


@router.patch("/api/admin/legal/subprocessors/{subprocessor_id}")
def admin_legal_subprocessor_patch(req: Request, subprocessor_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 50_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_subprocessor_put(%s,%s,%s,%s,%s) AS r",
                 (th, _uuid(subprocessor_id), json.dumps(_sp_payload(d, False)), reason, _ip(req)))


@router.post("/api/admin/legal/subprocessors/publish", status_code=201)
def admin_legal_subprocessor_publish(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    vf = d.get("valid_from")
    if vf is not None and not (isinstance(vf, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", vf)):
        raise Fail(422, "invalid", {"fields": {"valid_from": "invalid"}})
    return _call("SELECT ccm.admin_legal_subprocessor_publish(%s,%s,%s,%s,%s) AS r", (th, vf, d.get("confirm"), reason, _ip(req)))


INC_ENUMS = {"severity": ("low", "medium", "high", "critical"), "status": ("open", "assessing", "contained", "closed"),
             "risk": ("unknown", "none", "low", "risk", "high_risk")}
INC_TS = ("detected_at", "assessed_at", "authority_notified_at", "customers_notified_at")


def _inc_payload(d: dict, create: bool) -> dict:
    errs, out = {}, {}
    if create and not isinstance(d.get("title"), str):
        errs["title"] = "required"
    for k, v in d.items():
        if k == "reason":
            continue
        if k == "title":
            ok = isinstance(v, str) and 3 <= len(v.strip()) <= 200
        elif k in ("description", "customer_notice"):
            ok = v is None or (isinstance(v, str) and len(v) <= (10000 if k == "description" else 5000))
        elif k in INC_ENUMS:
            ok = v in INC_ENUMS[k]
        elif k in ("categories", "affected_orgs"):
            ok = isinstance(v, list) and len(v) <= (20 if k == "categories" else 10000) and all(isinstance(x, str) and 1 <= len(x) <= 100 for x in v)
        elif k == "jurisdictions":
            ok = isinstance(v, list) and 1 <= len(v) <= 3 and all(x in ("eu", "vn", "other") for x in v)
        elif k in INC_TS:
            if k == "detected_at" and not create:
                ok = False
            else:
                try:
                    ok = v is None or (isinstance(v, str) and datetime.fromisoformat(v.replace("Z", "+00:00")).tzinfo is not None)
                except ValueError:
                    ok = False
        else:
            ok = False
        if not ok:
            errs[k] = "invalid"
        out[k] = v
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


@router.get("/api/admin/legal/incidents")
def admin_legal_incidents(req: Request):
    th, _ = _op(req)
    return {"items": _call("SELECT ccm.admin_legal_incidents(%s,%s) AS r", (th, _ip(req))), "next_cursor": None}


@router.post("/api/admin/legal/incidents", status_code=201)
def admin_legal_incident_create(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 100_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_incident_put(%s,NULL,%s,%s,%s) AS r", (th, json.dumps(_inc_payload(d, True)), reason, _ip(req)))


@router.patch("/api/admin/legal/incidents/{incident_id}")
def admin_legal_incident_patch(req: Request, incident_id: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    d = body_json(raw, 100_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_incident_put(%s,%s,%s,%s,%s) AS r",
                 (th, _uuid(incident_id), json.dumps(_inc_payload(d, False)), reason, _ip(req)))


@router.post("/api/admin/legal/incidents/{incident_id}/notice")
def admin_legal_incident_notice(req: Request, incident_id: str, raw: bytes = Depends(raw_body)):
    """Mitteilung für betroffene Organisationen in der App freigeben. Es wird nichts versendet."""
    th, _ = _op(req, True)
    d = body_json(raw, 20_000)
    reason = _reason(d)
    return _call("SELECT ccm.admin_legal_incident_notice(%s,%s,%s,%s,%s) AS r", (th, _uuid(incident_id), d.get("confirm"), reason, _ip(req)))


@router.get("/api/admin/legal/dsr")
def admin_legal_dsr(req: Request):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_dsr(%s,%s) AS r", (th, _ip(req)))


@router.put("/api/admin/legal/dsr-deadlines/{jurisdiction}")
def admin_legal_dsr_deadline(req: Request, jurisdiction: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, True)
    if not re.fullmatch(r"[a-z]{2,10}", jurisdiction):
        raise Fail(404, "not_found")
    d = body_json(raw, 20_000)
    reason = _reason(d)
    days = d.get("days")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 90:
        raise Fail(422, "invalid", {"fields": {"days": "invalid"}})
    note = d.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise Fail(422, "invalid", {"fields": {"note": "invalid"}})
    return _call("SELECT ccm.admin_legal_dsr_deadline(%s,%s,%s,%s,%s,%s) AS r", (th, jurisdiction, days, note, reason, _ip(req)))


@router.get("/api/admin/legal/orgs/{org_id}/contract-fields")
def admin_legal_contract_fields(req: Request, org_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_legal_contract_fields(%s,%s,NULL,NULL,%s) AS r", (th, _org(org_id), _ip(req)))


@router.put("/api/admin/legal/orgs/{org_id}/contract-fields")
def admin_legal_contract_fields_put(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    """Vertragsangaben je Organisation (Platzhalter aus docs/legal/PLATZHALTER.md, z. B. fee_amount, pilot_start, jurisdiction,
    operator_signatory_name). Ersetzt die gespeicherten Angaben vollständig."""
    th, _ = _op(req, True)
    d = body_json(raw, 60_000)
    reason = _reason(d)
    errs: dict = {}
    fields = _fields(d, "fields", None, errs)
    if "fields" not in d:
        errs["fields"] = "required"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return _call("SELECT ccm.admin_legal_contract_fields(%s,%s,%s,%s,%s) AS r",
                 (th, _org(org_id), json.dumps(fields), reason, _ip(req)))
