"""Worker-Modul Formulare/Automationen (Rolle ccm_worker). Alle Entscheidungen in SECURITY DEFINER-Funktionen (070):
- form_confirm_round: bestätigte Formular-Anmeldungen -> Gruppen des Formulars (ccm.form_signups_confirm)
- detect_round: Auslöser je aktiver Automation erkennen (Prüfpunkt, ccm.automation_detect)
- advance_round: fällige Läufe fortsetzen (ccm.automation_advance). Versand nur über ccm.enqueue_message (regular) bzw.
  Einzel-Kampagne mit den Prüfungen von enqueue_campaign (marketing); die Mails selbst verschickt send_round in worker.py.
Jeder Eintrag in eigener Transaktion; Protokolle ohne Adressen und Inhalte."""
from __future__ import annotations

import json

from . import db


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "automation", "event": event, **kw}, default=str), flush=True)


def form_confirm_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.form_signups_confirm(%s) AS n", (100,))
            n = cur.fetchone()["n"] or 0
        if n:
            log("form_signups_confirmed", count=n)
        return n
    except Exception as e:  # noqa: BLE001
        log("form_confirm_error", error=type(e).__name__)
        return 0


def detect_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT automation_id, org_id FROM ccm.automation_detect_candidates(%s)", (20,))
            todo = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        log("detect_claim_error", error=type(e).__name__)
        return 0
    enrolled = 0
    for t in todo:
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.automation_detect(%s) AS n", (t["automation_id"],))
                n = cur.fetchone()["n"] or 0
            enrolled += n
            if n:
                log("enrolled", automation=t["automation_id"], org=t["org_id"], count=n)
        except Exception as e:  # noqa: BLE001
            log("detect_error", automation=t["automation_id"], error=type(e).__name__)
    return enrolled


def advance_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT run_id, org_id FROM ccm.automation_due_runs(%s)", (50,))
            todo = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        log("advance_claim_error", error=type(e).__name__)
        return 0
    for t in todo:
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.automation_advance(%s) AS r", (t["run_id"],))
                r = cur.fetchone()["r"] or {}
            if not r.get("skipped"):
                log("run", run=t["run_id"], org=t["org_id"], status=r.get("status"), step=r.get("step_index"), sent=r.get("sent"),
                    reason=r.get("reason"))
        except Exception as e:  # noqa: BLE001
            log("advance_error", run=t["run_id"], error=type(e).__name__)
    return len(todo)


ROUNDS = [form_confirm_round, detect_round, advance_round]
