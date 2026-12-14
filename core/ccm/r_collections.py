"""Serverbestätigte Vorlagenkollektionen je Organisation (Betreiberzuweisung).

Die Oberfläche zeigt eine exklusive Kollektion (z. B. 'sheslays-collection') nur, wenn GET /api/me sie in
`collection_grants` der aktiven Organisation liefert. Zuweisen/Entziehen nur operator_admin mit Pflichtgrund (Audit).
"""
from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, Request

from .app import Fail, body_json, raw_body
from .r_admin import _call, _ip, _op, _org_id, _reason

router = APIRouter()
_KEY = re.compile(r"^[a-z][a-z0-9-]{1,59}$")


@router.get("/api/admin/orgs/{org_id}/collections")
def admin_collections(req: Request, org_id: str):
    th, _ = _op(req)
    return _call("SELECT ccm.admin_collection_grants(%s,%s) AS r", (th, _org_id(org_id)))


@router.put("/api/admin/orgs/{org_id}/collections/{collection_key}")
def admin_collection_put(req: Request, org_id: str, collection_key: str, raw: bytes = Depends(raw_body)):
    th, _ = _op(req, write=True)
    org_id = _org_id(org_id)
    if not _KEY.match(collection_key):
        raise Fail(422, "invalid", {"fields": {"collection_key": "invalid"}})
    d = body_json(raw, 5_000)
    reason = _reason(d)
    if "can_use" not in d or d["can_use"] not in (True, False, None):
        raise Fail(422, "invalid", {"fields": {"can_use": "invalid"}})
    return _call("SELECT ccm.admin_collection_grant(%s,%s,%s,%s::jsonb,%s,%s) AS r",
                 (th, org_id, collection_key, json.dumps({"can_use": d["can_use"]}), reason, _ip(req)))
