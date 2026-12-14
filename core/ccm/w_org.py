"""Worker-Runde Strang Organisation: Monatsabschluss für die Abrechnung (ccm.billing_events, idempotent je Organisation,
Monat und Art) und Aufräumen (abgelaufene Einladungen, ausstehende Identitäten). Läuft höchstens alle 15 Minuten."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 900
MONTHS_BACK = 3            # abgeschlossene Monate, die nachgetragen werden, falls der Worker länger stand
_state = {"last": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "org", "event": event, **kw}, default=str), flush=True)


def org_round(force: bool = False) -> int:
    if not force and time.time() - _state["last"] < INTERVAL:
        return 0
    _state["last"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.billing_close_months(%s) AS n", (MONTHS_BACK,))
            billed = cur.fetchone()["n"]
            cur.execute("SELECT ccm.org_housekeeping() AS n")
            cleaned = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001
        log("org_round_error", error=type(e).__name__)
        return 0
    if billed or cleaned:
        log("org_round", billing_events=billed, cleaned=cleaned)
    # Nur neue Abrechnungsereignisse gelten als Arbeit; Aufräumen hält die Hauptschleife nicht wach
    return billed


ROUNDS = [org_round]
