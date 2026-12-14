"""Strang Domains/Postfächer, Worker-Runden: Sollzustand aus Postgres nach Mailcow abgleichen (Reconciler).

- sync_round: holt fällige Objekte (ccm.mail_sync_claim, Lease 5 Minuten, SKIP LOCKED) und wendet sie idempotent an
  (erst lesen, dann anlegen oder ändern; Löschen nur, wenn vorhanden). Fehler → ccm.mail_sync_done mit kurzem Code,
  erneuter Versuch mit exponentiellem Backoff (1 min … 6 h). Löschen von Postfächern erst nach 30 Tagen Schonfrist
  (bis dahin in Mailcow deaktiviert; Sicherung über das Mailcow-Backup, siehe docs/MAILSERVER.md).
- usage_round: Speicherverbrauch je Postfach aus Mailcow übernehmen (alle 30 Minuten).
- housekeeping_round: verfallene, unbestätigte Domain-Ansprüche entfernen (stündlich, auch ohne Mailcow).
Ohne MAILCOW_API_URL/MAILCOW_API_KEY ruht der Abgleich; Objekte bleiben 'pending_infrastructure'.
Logs enthalten nur Art, ID und Fehlercode – nie Adressen, Schlüssel oder Antworttexte."""
from __future__ import annotations

import json
import time

from . import db, mailcow
from .mailcow import MailcowError

SYNC_INTERVAL = 20
USAGE_INTERVAL = 1800
HOUSE_INTERVAL = 3600
BATCH = 25
_state = {"sync": 0.0, "usage": 0.0, "house": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "domains", "event": event, **kw}, default=str), flush=True)


# ------------------------------------------------------------------ Anwenden je Art (-> data für mail_sync_done)
def apply_domain(mc: mailcow.Mailcow, it: dict) -> dict:
    if it["delete"]:
        mc.delete_domain(it["domain"])
        return {"deleted": True}
    mc.ensure_domain(it["domain"], bool(it["active"]), it.get("storage_bytes"))
    return {"dkim_txt": mc.dkim(it["domain"], it["dkim_selector"])}


def apply_mailbox(mc: mailcow.Mailcow, it: dict) -> dict:
    addr = it["address"]
    if it["delete"]:
        mc.delete_alias(addr, it.get("forward_alias_id"))
        mc.delete_mailbox(addr)
        return {"deleted": True}
    mc.ensure_mailbox(it["local_part"], it["domain"], it["name"], int(it["quota_bytes"]), bool(it["active"]),
                      list(it.get("sender_acl") or []))
    fwd = [a for a in (it.get("forward_to") or []) if a != addr]
    if fwd and it["active"]:
        goto = ([addr] if it.get("forward_keep_copy") else []) + fwd
        return {"forward_alias_id": mc.ensure_alias(addr, goto, True, it.get("forward_alias_id"))}
    if it.get("forward_alias_id") or fwd:
        mc.delete_alias(addr, it.get("forward_alias_id"))
    return {"forward_alias_id": None}


def apply_alias(mc: mailcow.Mailcow, it: dict) -> dict:
    goto = list(it.get("goto") or [])
    if it["delete"] or not goto or it.get("unsupported"):
        mc.delete_alias(it["address"], it.get("mailcow_alias_id"))
        out = {"deleted": True} if it["delete"] else {"mailcow_alias_id": None}
        if it.get("unsupported") and not it["delete"]:
            out["state"] = "unsupported"
        return out
    return {"mailcow_alias_id": mc.ensure_alias(it["address"], goto, bool(it["active"]), it.get("mailcow_alias_id"))}


def apply_app_password(mc: mailcow.Mailcow, it: dict) -> dict:
    mc.delete_app_password(int(it["mailcow_id"]))
    return {}


APPLY = {"domain": apply_domain, "mailbox": apply_mailbox, "alias": apply_alias, "list": apply_alias,
         "app_password": apply_app_password}


def _done(it: dict, ok: bool, err: str | None, data: dict | None):
    with db.system() as cur:
        cur.execute("SELECT ccm.mail_sync_done(%s, %s, %s, %s, %s)", (it["kind"], it["id"], ok, err, json.dumps(data or {})))


def sync_round(force: bool = False, client: mailcow.Mailcow | None = None) -> int:
    if not mailcow.configured() and client is None:
        return 0
    if not force and time.time() - _state["sync"] < SYNC_INTERVAL:
        return 0
    _state["sync"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.mail_sync_claim(%s) AS j", (BATCH,))
            items = [r["j"] for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001 – Runde darf die Schleife nie beenden
        log("claim_error", error=type(e).__name__)
        return 0
    if not items:
        return 0
    mc = client or mailcow.Mailcow.from_env()
    ok_n = 0
    try:
        for it in items:
            try:
                data = APPLY[it["kind"]](mc, it)
                ok, err = True, None
            except MailcowError as e:
                data, ok, err = None, False, e.code
            except Exception as e:  # noqa: BLE001
                data, ok, err = None, False, f"internal_{type(e).__name__}"
            try:
                _done(it, ok, err, data)
            except Exception as e:  # noqa: BLE001
                log("done_error", kind=it["kind"], id=it["id"], error=type(e).__name__)
                continue
            if ok:
                ok_n += 1
            else:
                log("sync_error", kind=it["kind"], id=it["id"], error=err)
    finally:
        if client is None:
            mc.close()
    log("sync", claimed=len(items), ok=ok_n)
    if len(items) >= BATCH:
        _state["sync"] = 0.0
    return len(items)


def usage_round(force: bool = False, client: mailcow.Mailcow | None = None) -> int:
    if not mailcow.configured() and client is None:
        return 0
    if not force and time.time() - _state["usage"] < USAGE_INTERVAL:
        return 0
    _state["usage"] = time.time()
    try:
        mc = client or mailcow.Mailcow.from_env()
        try:
            items = mc.mailbox_usage()
        finally:
            if client is None:
                mc.close()
        with db.system() as cur:
            cur.execute("SELECT ccm.mail_usage_update(%s) AS n", (json.dumps(items),))
            n = cur.fetchone()["n"]
    except MailcowError as e:
        log("usage_error", error=e.code)
        return 0
    except Exception as e:  # noqa: BLE001
        log("usage_error", error=type(e).__name__)
        return 0
    if n:
        log("usage", updated=n)
    return 0       # Verbrauch hält die Hauptschleife nicht wach


def housekeeping_round(force: bool = False) -> int:
    if not force and time.time() - _state["house"] < HOUSE_INTERVAL:
        return 0
    _state["house"] = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.mail_housekeeping() AS n")
            n = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001
        log("housekeeping_error", error=type(e).__name__)
        return 0
    if n:
        log("housekeeping", expired_claims=n)
    return 0


ROUNDS = [sync_round, usage_round, housekeeping_round]
