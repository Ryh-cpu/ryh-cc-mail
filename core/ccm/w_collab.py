"""Strang Zusammenarbeit, Worker-Runden (alle Mandanten):
- housekeeping (höchstens alle 10 Minuten, ccm.collab_housekeeping): gelesene Benachrichtigungen nach 90 Tagen, alle nach
  180 Tagen löschen; Kommentare, Zustand, Sterne, Zurückstellungen, Verlauf und Benachrichtigungen endgültig gelöschter
  Elemente entfernen; abgelaufene Entwurfssperren leeren
- unsnooze (höchstens jede Minute, ccm.collab_unsnooze): abgelaufene Zurückstellungen (Unterhaltungen) aufheben
Protokolliert nur Zahlen. Versendet nichts (E-Mail-Zusammenfassung folgt später)."""
from __future__ import annotations

import json
import time

from . import db

INTERVAL = 600
UNSNOOZE_INTERVAL = 60
_last = {"housekeeping": 0.0, "unsnooze": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "module": "collab", "event": event, **kw}, default=str), flush=True)


def _run(name: str, fn: str, interval: int, force: bool) -> int:
    now = time.time()
    if not force and now - _last[name] < interval:
        return 0
    _last[name] = now
    try:
        with db.system() as cur:
            cur.execute(f"SELECT ccm.{fn}() AS n")
            n = cur.fetchone()["n"] or 0
    except Exception as e:  # noqa: BLE001 – Runde darf die Schleife nie beenden
        log(f"{name}_error", error=type(e).__name__)
        return 0
    if n:
        log(name, count=n)
    return n


def housekeeping_round(force: bool = False) -> int:
    return _run("housekeeping", "collab_housekeeping", INTERVAL, force)


def unsnooze_round(force: bool = False) -> int:
    return _run("unsnooze", "collab_unsnooze", UNSNOOZE_INTERVAL, force)


ROUNDS = [housekeeping_round, unsnooze_round]
