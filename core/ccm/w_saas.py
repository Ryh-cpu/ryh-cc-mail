"""Worker-Runden Strang SaaS: Lebenszeichen für /api/admin/health (jede Minute), Aufbewahrungsrichtlinien je Organisation
(ccm.retention_round, höchstens einmal je ~20 h und Organisation; legal_hold überspringt) und Aufräumen abgelaufener
Registrierungen. Der Papierkorb wird weiter von w_mailbox.purge_round (ccm.mailbox_purge_due, ab 170 mit Frist je Organisation)
geleert. Das Protokoll (ccm.audit) wird nie berührt."""
from __future__ import annotations

import json
import socket
import time

from . import db

BEAT_INTERVAL = 60
RETENTION_INTERVAL = 900
_state = {"beat": 0.0, "retention": 0.0}
WORKER = ("ccm-worker-" + socket.gethostname().split(".")[0].lower())[:40]


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "saas", "event": event, **kw}, default=str), flush=True)


def _ops(code: str):
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.ops_event('worker', %s, NULL, 'error')", (code,))
    except Exception:  # noqa: BLE001
        pass


def heartbeat_round(force: bool = False) -> int:
    if not force and time.time() - _state["beat"] < BEAT_INTERVAL:
        return 0
    _state["beat"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.worker_beat(%s)", (WORKER,))
    except Exception as e:  # noqa: BLE001
        log("heartbeat_error", error=type(e).__name__)
    return 0      # kein „Arbeitsschritt“: Worker soll deswegen nicht sofort erneut laufen


def retention_round(force: bool = False, limit: int = 20) -> int:
    if not force and time.time() - _state["retention"] < RETENTION_INTERVAL:
        return 0
    _state["retention"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.retention_round(%s) AS n", (limit,))
            n = cur.fetchone()["n"]
            cur.execute("SELECT ccm.saas_housekeeping() AS n")
            h = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001 – keine Details (könnten Inhalte enthalten)
        log("retention_round_error", error=type(e).__name__)
        _ops("saas_retention_round_failed")
        return 0
    if n or h:
        log("retention_round", changed=n, signups_cleaned=h)
    return n


ROUNDS = [heartbeat_round, retention_round]
