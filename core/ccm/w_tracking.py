"""Worker-Modul Öffnungen/Klicks: Aufbewahrung. Rohereignisse (ccm.tracking_events, nur Modus per_recipient) werden nach
90 Tagen gelöscht; die Zähler ohne Empfängerbezug (ccm.tracking_counts) bleiben. Läuft höchstens einmal pro Stunde.
Das Umschreiben der Links beim Versand steckt in ccm/tracking.py (Aufruf aus worker.build_payload / w_campaigns.render)."""
from __future__ import annotations

import json
import time

from . import db

RETENTION_DAYS = 90
INTERVAL = 3600
_last = 0.0


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "tracking", "event": event, **kw}, default=str), flush=True)


def purge_round(force: bool = False) -> int:
    global _last
    if not force and time.time() - _last < INTERVAL:
        return 0
    _last = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.tracking_purge(%s) AS n", (RETENTION_DAYS,))
            n = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001 – keine Details
        log("purge_error", error=type(e).__name__)
        return 0
    if n:
        log("purged", events=n)
    return 0          # Aufräumen zählt nicht als Arbeit (Worker soll danach nicht ohne Pause weiterlaufen)


ROUNDS = [purge_round]
