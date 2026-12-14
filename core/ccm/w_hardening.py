"""Worker-Runden Härtung (Migration 200): Reputationswächter (Bounce-/Beschwerdequote je Organisation und Strom → nur Marketing
pausieren, transaktional nur warnen), Erkennung kompromittierter Konten/Postfächer (Versandsperre + Betreiberwarnung + Protokoll)
und Aufräumen des Versuchsprotokolls. Alle fünf Minuten; Fehler werden nur als Typ gemeldet (keine Inhalte/Adressen)."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 300
CLEANUP_INTERVAL = 6 * 3600
_state = {"watch": 0.0, "cleanup": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "hardening", "event": event, **kw}, default=str), flush=True)


def _run(fn: str) -> int:
    try:
        with db.system() as cur:
            cur.execute(f"SELECT ccm.{fn}() AS n")
            return int(cur.fetchone()["n"] or 0)
    except Exception as e:  # noqa: BLE001
        log("round_error", fn=fn, error=type(e).__name__)
        db.ops_event("worker", f"hardening_{fn}_failed")
        return 0


def watch_round(force: bool = False) -> int:
    if not force and time.time() - _state["watch"] < INTERVAL:
        return 0
    _state["watch"] = time.time()
    rep = _run("hard_reputation_watch")
    sec = _run("hard_compromise_watch")
    if rep or sec:
        log("watch", reputation=rep, security=sec)
    return 0          # Hintergrundprüfung: kein Grund, den Worker sofort erneut laufen zu lassen


def cleanup_round(force: bool = False) -> int:
    if not force and time.time() - _state["cleanup"] < CLEANUP_INTERVAL:
        return 0
    _state["cleanup"] = time.time()
    n = _run("hard_cleanup")
    if n:
        log("cleanup", removed=n)
    return 0


ROUNDS = [watch_round, cleanup_round]
