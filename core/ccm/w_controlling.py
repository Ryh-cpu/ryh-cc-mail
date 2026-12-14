"""Worker-Runde Strang Controlling: Verbrauch je Organisation und Monat fortschreiben (ccm.ctl_collect_due, 198_controlling.sql).

Je Organisation höchstens einmal je Stunde (die Datenbank merkt sich computed_at des laufenden Monats); abgeschlossene Vormonate
werden beim nächsten Lauf endgültig berechnet und eingefroren, danach Warnungen (Kontingent, Anstieg, Wirtschaftlichkeit des
Vormonats) geprüft. Idempotent: ein zweiter Lauf in derselben Stunde ändert nichts. Keine Sperren, nur Warnungen."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 300          # alle 5 Minuten nachsehen, welche Organisationen fällig sind
BATCH = 50
_state = {"last": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "controlling", "event": event, **kw}, default=str), flush=True)


def collect_round(force: bool = False) -> int:
    if not force and time.time() - _state["last"] < INTERVAL:
        return 0
    _state["last"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.ctl_collect_due(%s) AS n", (BATCH,))
            changed = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001 – keine Details (könnten Inhalte enthalten)
        log("collect_round_error", error=type(e).__name__)
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.ops_event('worker', 'controlling_round_failed', NULL, 'error')")
        except Exception:  # noqa: BLE001
            pass
        return 0
    if changed:
        log("collect_round", rows_changed=changed)
    return changed


ROUNDS = [collect_round]
