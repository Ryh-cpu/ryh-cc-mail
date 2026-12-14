"""Optionale Zuordnung lokaler Objekte zu Stripe-IDs (nur Vorbereitung, keine Stripe-Anbindung).

RyhCC Mail bleibt führend für Tarife, Kontingente, Funktionen, Verbrauch und Controlling. Zahlung, Abos und Rechnungen
übernimmt später Stripe – erst auf ausdrücklichen Auftrag. Hier werden ausschließlich IDs gespeichert (keine Schlüssel).
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request

from .app import Fail, body_json, raw_body
from .r_admin import _call, _ip, _op, _reason

router = APIRouter()
_KINDS = ("plan", "addon", "plan_price", "addon_price", "org")


@router.get("/api/admin/billing/stripe-refs")
def stripe_refs(req: Request, local_kind: str = ""):
    th, _ = _op(req)
    if local_kind and local_kind not in _KINDS:
        raise Fail(422, "invalid", {"fields": {"local_kind": "invalid"}})
    return _call("SELECT ccm.admin_stripe_refs(%s,%s) AS r", (th, local_kind or None))


@router.put("/api/admin/billing/stripe-refs")
def stripe_ref_put(req: Request, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    d = body_json(raw, 5_000)
    reason = _reason(d)
    bad = {k: "unknown" for k in d if k not in ("local_kind", "local_id", "ref_type", "stripe_id", "reason")}
    if bad:
        raise Fail(422, "invalid", {"fields": bad})
    p = {k: d.get(k) for k in ("local_kind", "local_id", "ref_type")}
    if "stripe_id" in d:
        p["stripe_id"] = d["stripe_id"]
    return _call("SELECT ccm.admin_stripe_ref_put(%s,%s::jsonb,%s,%s) AS r", (th, json.dumps(p), reason, _ip(req)))
