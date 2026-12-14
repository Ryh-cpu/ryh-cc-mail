"""Worker-Runde Strang Recht (199): ccm.legal_worker_round höchstens alle 10 Minuten –
veröffentlichte Dokumentversionen zum Datum valid_from in Kraft setzen (ältere derselben Sprache werden abgelöst; nie etwas, das
nicht bereits durch den Betreiber veröffentlicht wurde), Fristwarnungen für Betroffenenanfragen und Meldefristen bei
Sicherheitsvorfällen (nur Betriebsereignisse, KEIN Versand), verschlüsselte Adressen alter Anfragen löschen."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 600
_state = {"last": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "legal", "event": event, **kw}, default=str), flush=True)


def legal_round(force: bool = False) -> int:
    if not force and time.time() - _state["last"] < INTERVAL:
        return 0
    _state["last"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.legal_worker_round() AS r")
            r = cur.fetchone()["r"]
    except Exception as e:  # noqa: BLE001 – keine Details (könnten Inhalte enthalten)
        log("legal_round_error", error=type(e).__name__)
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.ops_event('worker', 'legal_round_failed', NULL, 'error')")
        except Exception:  # noqa: BLE001
            pass
        return 0
    n = sum(int(v or 0) for v in r.values())
    if n:
        log("legal_round", **r)
    return r.get("in_force", 0) + r.get("superseded", 0)


ROUNDS = [legal_round]
