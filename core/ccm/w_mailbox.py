"""Strang Postfach, Worker-Runde: Papierkorb nach 30 Tagen endgültig leeren (ccm.mailbox_purge_due, alle Mandanten).
Läuft höchstens alle 10 Minuten; sind noch mehr fällige Einträge da (volle Charge), sofort weiter. Protokolliert nur Zahlen."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 600
BATCH = 200
_last = 0.0


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "module": "mailbox", "event": event, **kw}, default=str), flush=True)


def purge_round(force: bool = False) -> int:
    global _last
    now = time.time()
    if not force and now - _last < INTERVAL:
        return 0
    _last = now
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.mailbox_purge_due(%s) AS n", (BATCH,))
            n = cur.fetchone()["n"] or 0
    except Exception as e:  # noqa: BLE001 – Runde darf die Schleife nie beenden
        log("purge_error", error=type(e).__name__)
        return 0
    if n:
        log("purge", purged=n)
    if n >= BATCH:
        _last = 0.0      # weitere fällige Einträge in der nächsten Runde
    return n


ROUNDS = [purge_round]
