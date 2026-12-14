"""Worker-Runde Strang Betreiber-Admin: stündlich Zustellqualität je Organisation und Tag (ccm.quality_daily, idempotent) und
Warnungen daraus (ccm.ops_events: Beschwerden > 0,08 % warn, Bounces >= 4 % warn, Notbremse error). Beim ersten Lauf nach dem
Start werden 35 Tage nachgerechnet, danach jeweils die letzten 3 Tage (Zustellereignisse kommen verzögert)."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 3600
BACKFILL_DAYS = 35
RECENT_DAYS = 3
_state = {"last": 0.0, "backfilled": False}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "admin", "event": event, **kw}, default=str), flush=True)


def quality_round(force: bool = False) -> int:
    if not force and time.time() - _state["last"] < INTERVAL:
        return 0
    _state["last"] = time.time()
    days = RECENT_DAYS if _state["backfilled"] else BACKFILL_DAYS
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.quality_aggregate(%s) AS n", (days,))
            changed = cur.fetchone()["n"]
            cur.execute("SELECT ccm.ops_quality_alerts() AS n")
            alerts = cur.fetchone()["n"]
        _state["backfilled"] = True
    except Exception as e:  # noqa: BLE001 – keine Details (könnten Inhalte enthalten)
        log("quality_round_error", error=type(e).__name__)
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.ops_event('worker', 'admin_quality_round_failed', NULL, 'error')")
        except Exception:  # noqa: BLE001
            pass
        return 0
    if changed or alerts:
        log("quality_round", days=days, rows_changed=changed, alerts=alerts)
    return changed


ROUNDS = [quality_round]
