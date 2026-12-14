"""Datenbankzugriff. Mandantendaten nur in tenant(): setzt ccm.org_id für genau diese Transaktion (RLS greift)."""
from __future__ import annotations

import json
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .security import Fail

_pool: ConnectionPool | None = None

# HTTP-Status je Fehlercode der Datenbankfunktionen
STATUS = {
    "not_found": 404, "forbidden": 403, "no_membership": 403, "account_disabled": 403, "org_paused": 403,
    "sending_locked": 403, "marketing_locked": 403, "already_sent": 409, "version_conflict": 409,
    "idempotency_key_reused": 409, "confirm_mismatch": 409, "send_blocked": 422, "limit_reached": 429,
    "requires_double_opt_in": 409, "too_recent": 409,
    "legal_hold": 409, "role_in_use": 409, "registration_closed": 403, "signup_invalid": 410,   # 170_saas
}


def pool(dsn_env: str = "CCM_DB_DSN") -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(os.environ[dsn_env], min_size=1, max_size=int(os.environ.get("CCM_DB_POOL", "10")),
                               kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    return _pool


def _translate(e: psycopg.Error):
    msg = (e.diag.message_primary or "") if e.diag else ""
    if msg.startswith("ccm:"):
        code = msg[4:]
        details = None
        if e.diag.message_detail:
            try:
                details = json.loads(e.diag.message_detail)
            except ValueError:
                details = None
        raise Fail(STATUS.get(code, 400), code, details) from None
    if isinstance(e, psycopg.errors.UniqueViolation):
        raise Fail(409, "conflict") from None
    if isinstance(e, psycopg.errors.CheckViolation):
        raise Fail(422, "invalid") from None
    raise e


@contextmanager
def system():
    """Nur für SECURITY DEFINER-Funktionen ohne Mandantenkontext (Anmeldung, Sitzung, Webhook)."""
    with pool().connection() as conn:
        try:
            with conn.transaction(), conn.cursor() as cur:
                yield cur
        except psycopg.Error as e:
            _translate(e)


@contextmanager
def tenant(org_id: str):
    if not org_id:
        raise Fail(401, "unauthenticated")
    with pool().connection() as conn:
        try:
            with conn.transaction(), conn.cursor() as cur:
                cur.execute("SELECT set_config('ccm.org_id', %s, true)", (org_id,))
                yield cur
        except psycopg.Error as e:
            _translate(e)


_ops_last: dict = {}


def ops_event(component: str, code: str, org: str | None = None, level: str = "error"):
    """Technisches Ereignis für die Betreiberkonsole (ccm.ops_event, Migration 090). Nie Inhalte/Adressen im Code.
    Höchstens einmal je Minute und Schlüssel je Prozess; Fehler hier dürfen nie den eigentlichen Ablauf stören."""
    k = (component, code, org)
    now = __import__("time").time()
    if now - _ops_last.get(k, 0) < 60:
        return
    _ops_last[k] = now
    try:
        with system() as cur:
            cur.execute("SELECT ccm.ops_event(%s, %s, %s, %s)", (component, code[:80], org, level))
    except Exception:  # noqa: BLE001
        pass
