"""Strang Recht (199_legal.sql): Betroffenenanfragen (DSGVO Art. 15–21, Vietnam Dekret 13/2023 / PDPL entsprechend),
Aufbewahrungsbericht, Versionen der Einwilligungstexte. Vertrag: api/fragments/legal.yaml.

Keine Parallelfunktionen: Die Ausführung einer Anfrage ruft die bestehenden Endpunkte auf –
  Auskunft/Übertragbarkeit → GET /api/contacts/{id}/data-export (um bisher fehlende Bereiche ergänzt),
  Berichtigung → PATCH /api/contacts/{id}, Löschung → POST /api/contacts/{id}/forget (Sperre per Hash bleibt),
  Widerspruch → POST /api/contacts/{id}/consents/withdraw + Marketing-Sperre/Messungs-Widerspruch,
  Einschränkung → Kennzeichen am Kontakt (kein Versand, keine Automation, keine KI).
Organisationsexport und Löschantrag der Organisation bleiben GET /api/org/export und POST /api/org/deletion-request.
Die Adresse der betroffenen Person wird nur verschlüsselt (AES-GCM) und als Hash gespeichert, nie protokolliert."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from . import content as C
from . import db
from .app import Fail, audit, body_json, client_ip, contacts_patch, ctx, need, raw_body
from .r_contacts import consents_withdraw, contact_data_export, contact_forget
from .r_legal import _remap
from .security import ip_prefix, seal, unseal

router = APIRouter()

KINDS = ("access", "rectification", "erasure", "restriction", "objection", "portability")
STATUSES = ("open", "in_progress", "completed", "rejected")
DSR_COLS = ("dsr_id, kind, contact_id, jurisdiction, received_at, due_at, status, handled_by, evidence, note, created_by, created_at, "
            "updated_at, completed_at, warned_at, overdue_flagged_at, (subject_enc IS NOT NULL) AS has_subject")


def _h(org: str, email_norm: str) -> bytes:
    return hashlib.sha256(f"{org}:{email_norm}".encode()).digest()


def _uuid(v) -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError:
        raise Fail(404, "not_found") from None


def _out(r: dict) -> dict:
    r = dict(r)
    r["overdue"] = r["status"] in ("open", "in_progress") and r["due_at"] < datetime.now(timezone.utc)
    return r


def _ts(v, field: str, errs: dict):
    if v is None:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        if t.tzinfo is None:
            raise ValueError
        return t
    except ValueError:
        errs[field] = "invalid"
        return None


@router.get("/api/privacy/requests")
def privacy_requests(req: Request, status: str = ""):
    c = ctx(req)
    need(c, "contacts.export")
    if status and status not in STATUSES:
        raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {DSR_COLS} FROM ccm.dsr_requests" + (" WHERE status = %s" if status else "")
                    + " ORDER BY created_at DESC, dsr_id DESC LIMIT 500", (status,) if status else ())
        return {"items": [_out(r) for r in cur.fetchall()], "next_cursor": None}


@router.post("/api/privacy/requests", status_code=201)
def privacy_request_create(req: Request, raw: bytes = Depends(raw_body)):
    """Anfrage erfassen. Frist = Eingang + Tage der Rechtsordnung (Standard 30; Betreiber pflegt die Werte)."""
    c = ctx(req)
    need(c, "contacts.export")
    d = body_json(raw, 20_000)
    errs: dict = {}
    kind = d.get("kind")
    if kind not in KINDS:
        errs["kind"] = "invalid"
    email = d.get("email")
    if not isinstance(email, str) or not C.valid_email(email.strip()):
        errs["email"] = "invalid"
    jur = d.get("jurisdiction", "eu")
    if not isinstance(jur, str) or not jur.isalpha() or not 2 <= len(jur) <= 10:
        errs["jurisdiction"] = "invalid"
    rec = _ts(d.get("received_at"), "received_at", errs) or datetime.now(timezone.utc)
    if rec > datetime.now(timezone.utc) + timedelta(minutes=5):
        errs["received_at"] = "invalid"
    note = d.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 1000):
        errs["note"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    norm = email.strip().lower()
    did = uuid.uuid4()
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT days FROM ccm.dsr_deadlines WHERE jurisdiction = %s", (jur,))
        dl = cur.fetchone()
        if not dl:
            raise Fail(422, "invalid", {"fields": {"jurisdiction": "unknown"}})
        cur.execute("SELECT contact_id FROM ccm.contacts WHERE email_norm = %s", (norm,))
        k = cur.fetchone()
        cur.execute(f"""INSERT INTO ccm.dsr_requests(dsr_id, org_id, kind, subject_hash, subject_enc, contact_id, jurisdiction,
                                                    received_at, due_at, note, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {DSR_COLS}""",
                    (did, c["org_id"], kind, _h(c["org_id"], norm), seal(norm, f"dsr:{did}"), k["contact_id"] if k else None, jur,
                     rec, rec + timedelta(days=dl["days"]), note, c["user_id"]))
        row = cur.fetchone()
        audit(cur, c, "privacy.request_created", "dsr", str(did), {"kind": kind, "jurisdiction": jur, "contact_found": bool(k)}, req)
    return _out(row)


def _dsr(cur, dsr_id) -> dict:
    cur.execute(f"SELECT {DSR_COLS}, subject_enc FROM ccm.dsr_requests WHERE dsr_id = %s", (_uuid(dsr_id),))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


def _subject(r: dict) -> str | None:
    enc = r.pop("subject_enc", None)
    if not enc:
        return None
    try:
        return unseal(bytes(enc), f"dsr:{r['dsr_id']}")
    except Exception:  # noqa: BLE001 – Schlüsselwechsel/Beschädigung: Adresse nicht verfügbar
        return None


@router.get("/api/privacy/requests/{dsr_id}")
def privacy_request(req: Request, dsr_id: str):
    c = ctx(req)
    need(c, "contacts.export")
    with db.tenant(c["org_id"]) as cur:
        r = _dsr(cur, dsr_id)
    r["subject_email"] = _subject(r)
    return _out(r)


@router.patch("/api/privacy/requests/{dsr_id}")
def privacy_request_patch(req: Request, dsr_id: str, raw: bytes = Depends(raw_body)):
    """Status (open/in_progress/completed/rejected), Notiz oder Kontaktzuordnung ändern. Abgeschlossene Anfragen sind fest."""
    c = ctx(req)
    need(c, "contacts.export")
    d = body_json(raw, 20_000)
    errs, sets, args = {}, [], []
    if "status" in d:
        if d["status"] not in STATUSES:
            errs["status"] = "invalid"
        sets += ["status = %s", "completed_at = CASE WHEN %s IN ('completed','rejected') THEN now() ELSE NULL END", "handled_by = %s"]
        args += [d["status"], d["status"], c["user_id"]]
    if "note" in d:
        if d["note"] is not None and (not isinstance(d["note"], str) or len(d["note"]) > 1000):
            errs["note"] = "invalid"
        sets.append("note = %s")
        args.append(d["note"])
    cid = None
    if "contact_id" in d:
        try:
            cid = uuid.UUID(str(d["contact_id"])) if d["contact_id"] is not None else None
        except ValueError:
            errs["contact_id"] = "invalid"
        sets.append("contact_id = %s")
        args.append(cid)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with db.tenant(c["org_id"]) as cur:
        r = _dsr(cur, dsr_id)
        if r["status"] in ("completed", "rejected"):
            raise Fail(409, "invalid_state", {"status": r["status"]})
        if cid is not None:
            cur.execute("SELECT 1 FROM ccm.contacts WHERE contact_id = %s", (cid,))
            if not cur.fetchone():
                raise Fail(422, "invalid", {"fields": {"contact_id": "not_found"}})
        if sets:
            cur.execute(f"UPDATE ccm.dsr_requests SET {', '.join(sets)}, updated_at = now() WHERE dsr_id = %s", args + [r["dsr_id"]])
            audit(cur, c, "privacy.request_updated", "dsr", str(r["dsr_id"]), {"fields": sorted(k for k in d if k != "note") +
                                                                                 (["note"] if "note" in d else [])}, req)
        r = _dsr(cur, dsr_id)
    r.pop("subject_enc", None)
    return _out(r)


def _evidence(org: str, c: dict, dsr_id, action: str, result: dict, req: Request):
    with db.tenant(org) as cur:
        cur.execute("""UPDATE ccm.dsr_requests SET evidence = evidence || %s::jsonb, handled_by = %s, updated_at = now(),
                              status = CASE WHEN status = 'open' THEN 'in_progress' ELSE status END
                        WHERE dsr_id = %s""",
                    (json.dumps([{"action": action, "at": datetime.now(timezone.utc).isoformat(), "by": str(c["user_id"]),
                                  "result": result}]), c["user_id"], dsr_id))
        audit(cur, c, "privacy.request_executed", "dsr", str(dsr_id), {"action": action, **result}, req)


def _raw(d: dict) -> bytes:
    return json.dumps(d).encode()


@router.post("/api/privacy/requests/{dsr_id}/execute")
def privacy_request_execute(req: Request, dsr_id: str, raw: bytes = Depends(raw_body)):
    """Anfrage über die bestehenden Funktionen ausführen. Rechte zusätzlich je Aktion: Löschung contacts.delete,
    Berichtigung/Widerspruch/Einschränkung contacts.write. Ergebnis wird als Nachweis (ohne Inhalte) an der Anfrage vermerkt."""
    c = ctx(req)
    need(c, "contacts.export")
    d = body_json(raw, 50_000)
    org = c["org_id"]
    with db.tenant(org) as cur:
        r = _dsr(cur, dsr_id)
    subject = _subject(r)
    if r["status"] in ("completed", "rejected"):
        raise Fail(409, "invalid_state", {"status": r["status"]})
    kind, contact = r["kind"], r["contact_id"]
    did = r["dsr_id"]
    if kind in ("access", "portability"):
        if not contact:
            raise Fail(409, "invalid_state", {"reason": "no_contact"})
        resp = contact_data_export(req, contact)
        _evidence(org, c, did, "data_export", {"contact_id": str(contact)}, req)
        return resp
    if kind == "rectification":
        need(c, "contacts.write")
        if not contact:
            raise Fail(409, "invalid_state", {"reason": "no_contact"})
        changes = d.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise Fail(422, "invalid", {"fields": {"changes": "required"}})
        out = contacts_patch(req, contact, _raw(changes))
        _evidence(org, c, did, "rectified", {"fields": sorted(changes)}, req)
        return {"dsr_id": did, "action": "rectified", "result": {"contact": out}}
    if kind == "erasure":
        need(c, "contacts.delete")
        confirm = d.get("confirm_email")
        if not isinstance(confirm, str) or not subject or confirm.strip().lower() != subject:
            raise Fail(422, "invalid", {"fields": {"confirm_email": "mismatch"}})
        with _remap(), db.tenant(org) as cur:
            cur.execute("SELECT ccm.privacy_erase_extras(%s,%s,%s,%s,%s) AS r",
                        (org, _h(org, subject), subject, c["user_id"], ip_prefix(client_ip(req))))
            extras = cur.fetchone()["r"]
        res = {"extras": extras}
        if contact:
            res["forget"] = contact_forget(req, contact, _raw({"confirm_email": subject, "suppress": True}))
        _evidence(org, c, did, "erased", {"contact": bool(contact), "event_invitees": extras.get("event_invitees", 0)}, req)
        return {"dsr_id": did, "action": "erased", "result": json.loads(json.dumps(res, default=str))}
    need(c, "contacts.write")
    if not contact:
        raise Fail(409, "invalid_state", {"reason": "no_contact"})
    if kind == "objection":
        consent = consents_withdraw(req, contact, _raw({"note": "Widerspruch (Betroffenenanfrage)"}))
        with _remap(), db.tenant(org) as cur:
            cur.execute("SELECT ccm.privacy_object(%s,%s,%s,%s) AS r", (org, contact, c["user_id"], ip_prefix(client_ip(req))))
            res = cur.fetchone()["r"]
        _evidence(org, c, did, "objection", res, req)
        return {"dsr_id": did, "action": "objection", "result": dict(res, consent=json.loads(json.dumps(consent, default=str)))}
    lift = d.get("lift", False)
    if not isinstance(lift, bool):
        raise Fail(422, "invalid", {"fields": {"lift": "invalid"}})
    with _remap(), db.tenant(org) as cur:
        cur.execute("SELECT ccm.privacy_restrict(%s,%s,%s,%s,%s) AS r", (org, contact, not lift, c["user_id"], ip_prefix(client_ip(req))))
        res = cur.fetchone()["r"]
    _evidence(org, c, did, "restriction_lifted" if lift else "restricted", res, req)
    return {"dsr_id": did, "action": "restriction_lifted" if lift else "restricted", "result": res}


@router.get("/api/privacy/retention")
def privacy_retention(req: Request):
    """Welche Aufbewahrungsfristen gelten (Katalog + Einstellungen der Organisation) und wann zuletzt gelöscht wurde."""
    c = ctx(req)
    need(c, "org.settings")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT * FROM ccm.retention_catalog ORDER BY data_kind")
        cat = cur.fetchall()
        cur.execute("""SELECT trash_days, restore_days, mail_years, campaign_years, delete_after, legal_hold, last_run_at, last_result
                         FROM ccm.org_retention WHERE org_id = %s""", (c["org_id"],))
        ret = cur.fetchone()
        cur.execute("SELECT audit_retention_days FROM ccm.org_security WHERE org_id = %s", (c["org_id"],))
        sec = cur.fetchone()
    settings = dict(ret or {"trash_days": 30, "restore_days": 30, "mail_years": None, "campaign_years": None, "delete_after": "never",
                            "legal_hold": False, "last_run_at": None, "last_result": None})
    settings["audit_retention_days"] = sec["audit_retention_days"] if sec else None
    items = []
    for k in cat:
        val = settings.get(k["org_setting"]) if k["org_setting"] else None
        last = settings["last_run_at"] if k["job"] == "w_saas.retention_round" else k["last_run_at"]
        items.append({"data_kind": k["data_kind"], "title_de": k["title_de"], "title_en": k["title_en"], "rule": k["rule"],
                      "default_days": k["default_days"], "org_setting": k["org_setting"], "org_value": val, "job": k["job"],
                      "last_run_at": last})
    return {"items": items, "settings": settings, "legal_hold": settings["legal_hold"]}


CTV_COLS = "purpose, version, locale, text_body, sha256, created_by, created_at"


@router.get("/api/privacy/consent-texts")
def privacy_consent_texts(req: Request):
    c = ctx(req)
    need(c, "contacts.consent")
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {CTV_COLS} FROM ccm.consent_text_versions ORDER BY created_at DESC LIMIT 500")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/privacy/consent-texts", status_code=201)
def privacy_consent_text_create(req: Request, raw: bytes = Depends(raw_body)):
    """Wortlaut einer Einwilligungstext-Version festhalten (Nachweis zu consents.text_version). Unveränderlich; gleiche Version mit
    gleichem Text → 200."""
    c = ctx(req)
    need(c, "contacts.consent")
    d = body_json(raw, 30_000)
    errs = {}
    purpose = d.get("purpose", "marketing")
    if purpose not in ("marketing", "tracking"):
        errs["purpose"] = "invalid"
    ver = d.get("version")
    if not isinstance(ver, str) or not 1 <= len(ver) <= 40 or not all(ch.isalnum() or ch in "._-" for ch in ver):
        errs["version"] = "invalid"
    loc = d.get("locale")
    if loc not in ("de", "en", "vi"):
        errs["locale"] = "invalid"
    body = d.get("text")
    if not isinstance(body, str) or not 10 <= len(body.strip()) <= 10000:
        errs["text"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    sha = hashlib.sha256(body.encode()).hexdigest()
    with db.tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {CTV_COLS} FROM ccm.consent_text_versions WHERE purpose = %s AND version = %s AND locale = %s",
                    (purpose, ver, loc))
        old = cur.fetchone()
        if old:
            if old["sha256"] != sha:
                raise Fail(409, "conflict", {"reason": "version_exists"})
            return JSONResponse(json.loads(json.dumps(old, default=str)), status_code=200)
        cur.execute(f"""INSERT INTO ccm.consent_text_versions(org_id, purpose, version, locale, text_body, sha256, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING {CTV_COLS}""", (c["org_id"], purpose, ver, loc, body, sha, c["user_id"]))
        row = cur.fetchone()
        audit(cur, c, "privacy.consent_text_saved", "consent_text", f"{purpose}:{ver}:{loc}", None, req)
    return row


# Mustertexte für Einwilligungen (serverseitig, versioniert). Entwurf – rechtlich zu prüfen; die Organisation ersetzt
# {org_name} und hält den verwendeten Wortlaut über POST /api/privacy/consent-texts fest.
CONSENT_TEMPLATE_VERSION = "ccm-consent-2026-12-1"
CONSENT_TEMPLATES = {
    "marketing": {
        "de": "Ja, ich möchte den Newsletter von {org_name} per E-Mail erhalten. Meine Einwilligung kann ich jederzeit über den "
              "Abmeldelink in jeder E-Mail oder per Nachricht an {org_name} widerrufen. Hinweise zum Datenschutz: siehe "
              "Datenschutzerklärung von {org_name}.",
        "en": "Yes, I would like to receive the newsletter of {org_name} by e-mail. I can withdraw my consent at any time via the "
              "unsubscribe link in every e-mail or by contacting {org_name}. Privacy information: see the privacy policy of {org_name}.",
        "vi": "Tôi đồng ý nhận bản tin của {org_name} qua email. Tôi có thể rút lại sự đồng ý bất cứ lúc nào qua liên kết hủy đăng ký "
              "trong mỗi email hoặc bằng cách liên hệ {org_name}. Thông tin về bảo vệ dữ liệu: xem chính sách quyền riêng tư của "
              "{org_name}.",
    },
    "tracking": {
        "de": "Ich bin einverstanden, dass {org_name} misst, ob ich E-Mails öffne und Links anklicke, um die Inhalte zu verbessern. "
              "Diese Einwilligung ist freiwillig und jederzeit widerrufbar; ohne sie werden keine personenbezogenen Messungen erhoben.",
        "en": "I agree that {org_name} measures whether I open e-mails and click links in order to improve its content. This consent "
              "is voluntary and can be withdrawn at any time; without it, no personal measurement takes place.",
        "vi": "Tôi đồng ý để {org_name} đo lường việc tôi mở email và nhấp vào liên kết nhằm cải thiện nội dung. Sự đồng ý này là tự "
              "nguyện và có thể rút lại bất cứ lúc nào; nếu không đồng ý, sẽ không có đo lường cá nhân nào được thực hiện.",
    },
}


@router.get("/api/privacy/consent-templates")
def privacy_consent_templates(req: Request):
    """Mustertexte für Einwilligungen (Marketing, Messung) in de/en/vi mit Version – Entwurf, rechtlich zu prüfen."""
    ctx(req)
    return {"version": CONSENT_TEMPLATE_VERSION, "status": "draft", "review_required": True,
            "items": [{"purpose": p, "locale": loc, "text": t, "sha256": hashlib.sha256(t.encode()).hexdigest()}
                      for p, by in CONSENT_TEMPLATES.items() for loc, t in by.items()]}


@router.post("/api/privacy/consents", status_code=201)
def privacy_consent_record(req: Request, raw: bytes = Depends(raw_body)):
    """Manuelle Einwilligung bzw. Widerruf mit strukturiertem Nachweis: Quelle, Datum, Formular-/Textversion, Nachweis-Hash.
    Zweck marketing oder tracking (Messung). Erteilte manuelle Einwilligungen gelten in der Statistik als „ohne DOI“."""
    c = ctx(req)
    need(c, "contacts.consent")
    d = body_json(raw, 20_000)
    errs: dict = {}
    try:
        cid = uuid.UUID(str(d.get("contact_id")))
    except ValueError:
        cid = None
        errs["contact_id"] = "invalid"
    purpose = d.get("purpose", "marketing")
    if purpose not in ("marketing", "tracking"):
        errs["purpose"] = "invalid"
    status = d.get("status", "granted")
    if status not in ("granted", "withdrawn"):
        errs["status"] = "invalid"
    ev = d.get("evidence") if isinstance(d.get("evidence"), dict) else None
    if ev is None:
        errs["evidence"] = "required"
        ev = {}
    src = ev.get("source")
    if not isinstance(src, str) or not 2 <= len(src.strip()) <= 100:
        errs["evidence.source"] = "required"
    at = _ts(ev.get("date"), "evidence.date", errs)
    if at is None and "evidence.date" not in errs:
        errs["evidence.date"] = "required"
    tv = ev.get("text_version")
    if not isinstance(tv, str) or not 1 <= len(tv.strip()) <= 100:
        errs["evidence.text_version"] = "required"
    eh = ev.get("evidence_hash")
    if status == "granted" and (not isinstance(eh, str) or not 16 <= len(eh) <= 128 or not all(ch in "0123456789abcdef" for ch in eh.lower())):
        errs["evidence.evidence_hash"] = "required"
    note = d.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 500):
        errs["note"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _remap(), db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.privacy_record_consent(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], cid, purpose, status, at, tv.strip(), src.strip(), eh.lower() if isinstance(eh, str) else None,
                     note, c["user_id"], ip_prefix(client_ip(req))))
        return cur.fetchone()["r"]


@router.get("/api/privacy/consent-stats")
def privacy_consent_stats(req: Request):
    """Einwilligungen nach Nachweisart (jüngster Stand je Kontakt und Zweck); without_doi kennzeichnet manuelle Einwilligungen."""
    c = ctx(req)
    need(c, "contacts.consent")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.privacy_consent_stats(%s) AS r", (c["org_id"],))
        rows = cur.fetchone()["r"] or []
    granted = [r for r in rows if r["status"] == "granted"]
    return {"items": rows, "granted_with_doi": sum(r["contacts"] for r in granted if not r["without_doi"]),
            "granted_without_doi": sum(r["contacts"] for r in granted if r["without_doi"])}
