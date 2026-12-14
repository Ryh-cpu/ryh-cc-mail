"""Strang Controlling: Verbrauchs- und Kostencontrolling je Organisation in der Betreiberkonsole unter /api/admin/controlling/*.
Vertrag: api/fragments/controlling.yaml, Fachliches: docs/CONTROLLING.md, Datenmodell: core/sql/198_controlling.sql.

Zugriff (wie r_admin)
  * Nur Betreiber; alle anderen (auch ohne Sitzung) 404. Ohne MFA 403 mfa_required.
  * Verbrauch, Warnungen (ohne Wirtschaftlichkeit) und Währungen: alle drei Betreiberrollen.
  * Kosten, Umsätze, Margen, Einkaufs-/Verkaufspreise, Anbieterrechnungen, Einstellungen: nur operator_admin (403 forbidden).
  * Schreiben nur operator_admin mit Pflichtgrund; jede Handlung wird protokolliert (ohne Beträge).
Geld ist immer ganzzahlig (amount_minor, unit_price_micros); Wechselkurse sind Dezimal-Strings. Keine Buchung, keine Zahlung."""
from __future__ import annotations

import csv
import io
import json
import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from .app import Fail, body_json, raw_body
from .r_admin import _ip, _op, _reason, _tx
from .r_contacts import csv_safe

router = APIRouter()

# Fehlercodes der Funktionen ccm.admin_ctl_* (Status, den db.STATUS nicht kennt)
CODES = {"invalid": 422, "conflict": 409, "invalid_state": 409, "append_only": 409}
_ORG = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
_ID = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_MONTH = re.compile(r"^\d{4}-\d{2}$")
CONFIG_KEYS = ("report_currency", "ai_default_model", "threshold_unprofitable", "threshold_increase", "threshold_quota")
P = "/api/admin/controlling"


def _call(sql: str, args: tuple):
    try:
        with _tx() as cur:
            cur.execute(sql, args)
            return cur.fetchone()["r"]
    except Fail as e:
        if e.code in CODES and e.status == 400:
            raise Fail(CODES[e.code], e.code, e.details) from None
        raise


def _read_sql(req: Request, th: bytes, kind: str, params: dict) -> dict:
    return _call("SELECT ccm.admin_ctl_read(%s,%s,%s::jsonb,%s) AS r", (th, kind, json.dumps(params), _ip(req)))


def _read(req: Request, kind: str, params) -> dict:
    """Lesen für alle Betreiberrollen; Parameter erst nach der Rechteprüfung auswerten."""
    th, _ = _op(req)
    return _read_sql(req, th, kind, params())


def _read_admin(req: Request, kind: str, params) -> dict:
    """Lesen nur operator_admin (Kosten, Umsätze, Preise)."""
    th, _ = _op(req, write=True)
    return _read_sql(req, th, kind, params())


def _write(req: Request, op_kind: str, raw: bytes, **path) -> dict:
    """Schreiben nur operator_admin; Rechte vor Pfad- und Inhaltsprüfung. Pfadwerte überschreiben gleichnamige Felder."""
    th, _ = _op(req, write=True)
    extra = {k: PATH_CHECK[k](v) for k, v in path.items()}
    d = body_json(raw, 20_000)
    reason = _reason(d)
    data = {k: v for k, v in d.items() if k != "reason"}
    data.update(extra)
    return _call("SELECT ccm.admin_ctl_write(%s,%s,%s::jsonb,%s,%s) AS r", (th, op_kind, json.dumps(data), reason, _ip(req)))


def _month(v: str) -> dict:
    if not v:
        return {}
    if not _MONTH.match(v):
        raise Fail(422, "invalid", {"fields": {"month": "invalid"}})
    return {"month": v}


def _org(v: str) -> dict:
    if not v:
        return {}
    if not _ORG.match(v):
        raise Fail(422, "invalid", {"fields": {"org_id": "invalid"}})
    return {"org_id": v}


def _path_id(v: str, rx=_ID) -> str:
    if not rx.match(v):
        raise Fail(404, "not_found")
    return v


def _uuid(v: str) -> str:
    try:
        return str(uuid.UUID(v))
    except ValueError:
        raise Fail(404, "not_found") from None


def _price_kind(v: str) -> str:
    if v not in ("plan", "addon", "agreement"):
        raise Fail(404, "not_found")
    return v


def _price_id(v: int) -> int:
    if v < 1:
        raise Fail(404, "not_found")
    return v


def _config_key(v: str) -> str:
    if v not in CONFIG_KEYS:
        raise Fail(404, "not_found")
    return v


PATH_CHECK = {"plan_id": _path_id, "addon_id": _path_id, "org_id": lambda v: _path_id(v, _ORG), "invoice_id": _uuid,
              "alert_id": _uuid, "kind": _price_kind, "price_id": _price_id, "key": _config_key}


# =====================================================================================================
# Verbrauch (alle Betreiberrollen)
# =====================================================================================================
@router.get(P + "/usage")
def ctl_usage(req: Request, month: str = "", org_id: str = ""):
    return _read(req, "usage", lambda: {**_month(month), **_org(org_id)})


@router.get(P + "/usage/{org_id}")
def ctl_usage_org(req: Request, org_id: str, months: int = 12):
    def params():
        if not 1 <= months <= 24:
            raise Fail(422, "invalid", {"fields": {"months": "invalid"}})
        return {"org_id": _path_id(org_id, _ORG), "months": months}
    return _read(req, "usage_org", params)


@router.get(P + "/currencies")
def ctl_currencies(req: Request):
    return _read(req, "currencies", lambda: {})


@router.get(P + "/alerts")
def ctl_alerts(req: Request, status: str = "open", kind: str = "", org_id: str = ""):
    return _read(req, "alerts", lambda: {"status": status, **_org(org_id), **({"kind": kind} if kind else {})})


# =====================================================================================================
# Kosten/Umsatz (nur operator_admin)
# =====================================================================================================
@router.get(P + "/report")
def ctl_report(req: Request, month: str = "", org_id: str = ""):
    return _read_admin(req, "report", lambda: {**_month(month), **_org(org_id)})


CSV_HEADER = ["month", "currency", "org_id", "display_name", "plan_id", "revenue_minor", "revenue_status", "estimated_cost_minor",
              "contribution_minor", "margin_bp", "actual_cost_minor", "deviation_minor", "cost_type", "dimension", "quantity",
              "cost_estimated_minor", "cost_actual_minor"]


def _cell(v):
    """Zahlen unverändert (auch negative), Texte gegen Formel-Injection geschützt."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return v
    return csv_safe(v)


@router.get(P + "/report.csv")
def ctl_report_csv(req: Request, month: str = "", org_id: str = ""):
    rep = _read_admin(req, "report", lambda: {**_month(month), **_org(org_id)})
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_HEADER)
    for o in rep["orgs"]:
        head = [rep["month"], rep["report_currency"], o["org_id"], o["display_name"], o["plan_id"], o["revenue_minor"],
                o["revenue_status"], o["estimated_cost_minor"], o["contribution_minor"], o["margin_bp"], o["actual_cost_minor"],
                o["deviation_minor"]]
        w.writerow([_cell(x) for x in head + ["", "", "", "", ""]])
        for c in o["costs"]:
            w.writerow([_cell(x) for x in head + [c["cost_type"], c["dimension"], c["quantity"], c["estimated_minor"],
                                                 c["actual_minor"]]])
    name = f"controlling-{rep['month']}-{datetime.now(timezone.utc):%Y%m%d}.csv"
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post(P + "/collect")
def ctl_collect(req: Request, raw: bytes = Depends(raw_body)):
    return _write(req, "collect", raw)


@router.get(P + "/cost-prices")
def ctl_cost_prices(req: Request, cost_type: str = ""):
    return _read_admin(req, "cost_prices", lambda: {"cost_type": cost_type} if cost_type else {})


@router.post(P + "/cost-prices", status_code=201)
def ctl_cost_price_add(req: Request, raw: bytes = Depends(raw_body)):
    return _write(req, "cost_price", raw)


@router.get(P + "/fx-rates")
def ctl_fx_rates(req: Request):
    return _read_admin(req, "fx_rates", lambda: {})


@router.post(P + "/fx-rates", status_code=201)
def ctl_fx_rate_add(req: Request, raw: bytes = Depends(raw_body)):
    return _write(req, "fx_rate", raw)


@router.get(P + "/config")
def ctl_config(req: Request):
    return _read_admin(req, "config", lambda: {})


@router.put(P + "/config/{key}")
def ctl_config_put(req: Request, key: str, raw: bytes = Depends(raw_body)):
    return _write(req, "config", raw, key=key)


# =====================================================================================================
# Verkauf: Sichtbarkeit, Preisversionen, Freigabe, Vereinbarungen (nur operator_admin; nie buchbar)
# =====================================================================================================
@router.get(P + "/sales")
def ctl_sales(req: Request):
    return _read_admin(req, "sales", lambda: {})


@router.put(P + "/sales/plans/{plan_id}")
def ctl_sales_plan(req: Request, plan_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "plan_sales", raw, plan_id=plan_id)


@router.post(P + "/sales/plans/{plan_id}/prices", status_code=201)
def ctl_sales_plan_price(req: Request, plan_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "plan_price", raw, plan_id=plan_id)


@router.put(P + "/sales/addons/{addon_id}")
def ctl_sales_addon(req: Request, addon_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "addon_sales", raw, addon_id=addon_id)


@router.post(P + "/sales/addons/{addon_id}/prices", status_code=201)
def ctl_sales_addon_price(req: Request, addon_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "addon_price", raw, addon_id=addon_id)


@router.post(P + "/sales/prices/{kind}/{price_id}/release")
def ctl_sales_release(req: Request, kind: str, price_id: int, raw: bytes = Depends(raw_body)):
    return _write(req, "release", raw, kind=kind, price_id=price_id)


@router.get(P + "/sales/agreements")
def ctl_agreements(req: Request, org_id: str = ""):
    return _read_admin(req, "agreements", lambda: _org(org_id))


@router.post(P + "/sales/agreements", status_code=201)
def ctl_agreement_add(req: Request, raw: bytes = Depends(raw_body)):
    return _write(req, "agreement", raw)


@router.put(P + "/orgs/{org_id}/pricing")
def ctl_org_pricing(req: Request, org_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "org_pricing", raw, org_id=org_id)


# =====================================================================================================
# Tatsächliche Anbieterkosten (nur operator_admin)
# =====================================================================================================
@router.get(P + "/provider-invoices")
def ctl_invoices(req: Request, month: str = "", org_id: str = ""):
    return _read_admin(req, "invoices", lambda: {**_month(month), **_org(org_id)})


@router.post(P + "/provider-invoices", status_code=201)
def ctl_invoice_add(req: Request, raw: bytes = Depends(raw_body)):
    return _write(req, "invoice", raw)


@router.post(P + "/provider-invoices/{invoice_id}/void")
def ctl_invoice_void(req: Request, invoice_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "invoice_void", raw, invoice_id=invoice_id)


# =====================================================================================================
# Warnungen bestätigen/schließen (nur operator_admin)
# =====================================================================================================
@router.post(P + "/alerts/{alert_id}/acknowledge")
def ctl_alert_ack(req: Request, alert_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "alert_ack", raw, alert_id=alert_id)


@router.post(P + "/alerts/{alert_id}/close")
def ctl_alert_close(req: Request, alert_id: str, raw: bytes = Depends(raw_body)):
    return _write(req, "alert_close", raw, alert_id=alert_id)
