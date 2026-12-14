"""Strang Betrieb (ops): Betreiberansichten zu Systemzustand, Mailservern, Speicher, Postfachdiagnose, Datensicherung und
Wiederherstellungstests; Fortschrittsmeldungen für Störungen/Wartungen (Erweiterung von /api/admin/notices aus r_saas);
öffentliche Statusschnittstelle GET /api/public/status (auch Quelle der unabhängigen statischen Statusseite, deploy/status/).
Vertrag: api/fragments/ops.yaml. SQL: core/sql/201_ops.sql.

Zugriff wie r_admin: Nicht-Betreiber (auch ohne Sitzung) 404, ohne MFA 403 mfa_required, Schreiben nur operator_admin mit
Pflichtgrund; jede Handlung wird in der Datenbank protokolliert (ccm.op_log). Hostdaten (Dienste, Platte, Zertifikat, Version,
Sicherungen) liefert der Host selbst (deploy/ops/ops-collect.sh, deploy/backup.sh, deploy/ops/restore-test.sh) – die API sieht
weder Docker noch das Dateisystem des Hosts."""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from . import imapgw, mailcow
from .app import LIMIT, Fail, body_json, client_ip, raw_body
from .r_admin import _ORG, _call, _ip, _limit, _op, _reason

router = APIRouter()

NOTICE_STATUS = ("investigating", "identified", "monitoring", "resolved", "scheduled", "in_progress", "completed", "cancelled")
PUBLIC_RATE = (60, 60)           # je IP: 60 Abrufe je Minute (die Statusseite selbst ruft alle paar Minuten ab)
PUBLIC_CACHE = "public, max-age=30"


def _mail_configured() -> bool:
    return mailcow.configured()


def _webmail_configured() -> bool:
    return imapgw.configured()


# =====================================================================================================
# Betreiber: lesen
# =====================================================================================================
@router.get("/api/admin/ops/system")
def ops_system(req: Request):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_ops_system(%s,%s) AS r", (th, _ip(req)))


@router.get("/api/admin/ops/mailservers")
def ops_mailservers(req: Request):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_ops_mailservers(%s,%s,%s) AS r", (th, _mail_configured(), _ip(req)))


@router.get("/api/admin/ops/storage")
def ops_storage(req: Request):
    th, _ = _op(req)
    out = _call("SELECT ccm.admin_ops_storage(%s,%s) AS r", (th, _ip(req)))
    out["next_cursor"] = None
    return out


@router.get("/api/admin/ops/storage/orgs/{org_id}")
def ops_org_storage(req: Request, org_id: str):
    th, _ = _op(req)
    if not _ORG.match(org_id):
        raise Fail(404, "not_found")
    return _call("SELECT ccm.admin_ops_org_storage(%s,%s,%s) AS r", (th, org_id, _ip(req)))


@router.get("/api/admin/ops/mailboxes/{mailbox_id}")
def ops_mailbox(req: Request, mailbox_id: uuid.UUID):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_ops_mailbox(%s,%s,%s) AS r", (th, mailbox_id, _ip(req)))


@router.get("/api/admin/ops/backups")
def ops_backups(req: Request, limit: int = 30):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_ops_backups(%s,%s,%s) AS r", (th, _limit(limit, 30), _ip(req)))


# =====================================================================================================
# Betreiber: Fortschritt einer Störung/Wartung (operator_admin, Pflichtgrund)
# =====================================================================================================
@router.post("/api/admin/notices/{notice_id}/updates", status_code=201)
def notice_add_update(req: Request, notice_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d = body_json(raw, 20_000)
    bad = {k: "unknown" for k in d if k not in ("status", "message", "internal_note", "reason")}
    st = d.get("status")
    if st is not None and st not in NOTICE_STATUS:
        bad["status"] = "invalid"
    for k in ("message", "internal_note"):
        if d.get(k) is not None and not isinstance(d[k], str):
            bad[k] = "invalid"
    if bad:
        raise Fail(422, "invalid", {"fields": bad})
    reason = _reason(d)
    return _call("SELECT ccm.admin_notice_add_update(%s,%s,%s,%s,%s,%s,%s) AS r",
                 (th, notice_id, st, d.get("message"), d.get("internal_note"), reason, _ip(req)))


# =====================================================================================================
# Öffentlich: Statusdaten (ohne Anmeldung; nur Bereichszustände und öffentliche Texte)
# =====================================================================================================
@router.get("/api/public/status")
def public_status(req: Request):
    LIMIT.check(f"public_status:{client_ip(req) or '-'}", *PUBLIC_RATE)
    out = _call("SELECT ccm.ops_public_status_v2(%s,%s) AS r", (_mail_configured(), _webmail_configured()))
    body = json.loads(json.dumps(out, default=str))
    return JSONResponse(body, headers={"Cache-Control": PUBLIC_CACHE})
