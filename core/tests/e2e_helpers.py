"""Hilfen für die Ende-zu-Ende-Abläufe (test_e2e_flows.py).

Grundsätze:
- Nur Wegwerf-Mandanten (conftest.make_org) und Adressen auf reservierten Domains (example.org, *.test).
- Kein Netz: Resend wird wie in den bestehenden Tests über monkeypatch auf ccm.resend.send ersetzt (Outbox zeichnet auf),
  der Virenscanner (clamd) über ccm.worker.clamd_scan. Gemockte Abläufe sind keine echte Integration.
- Worker-Runden laufen mit der Datenbankrolle ccm_worker (eigener Pool, wie im Betrieb) über die echten Rundenfunktionen.
- Zeit wird nur über Zeitstempel in der Datenbank gesteuert (z. B. geplanter Termin in die Vergangenheit), nie über die Uhr.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from urllib.parse import urlparse

from psycopg.rows import dict_row

from .conftest import _dsn, add_test_recipient, make_org

REASON = "E2E-Test: Freigabe im Wegwerf-Mandanten"
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"e2e-webhook-secret-0123456789ab").decode()
_ADDR = re.compile(r"<([^<>@\s]+@[^<>\s]+)>\s*$")


# ------------------------------------------------------------------ Mandanten, Personen, Sitzungen
def new_org(su, prefix: str = "e2e", mode: str = "internal_only", test_recipients=()) -> dict:
    """Frischer Mandant mit versiegeltem (Test-)Schlüssel des Absenders, damit der Worker Mails bauen kann."""
    from ccm.security import seal
    o = make_org(su, f"{prefix}-{uuid.uuid4().hex[:8]}", mode=mode)
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_e2e_key", str(o["sender"])), o["sender"]))
    for e in test_recipients:
        add_test_recipient(su, o["org"], e)
    # „Senden rückgängig“ (180) hält Mails standardmäßig 10 s zurück; die Abläufe prüfen den Versand ohne Warten.
    # Das Rückruffenster selbst ist in test_msgextras.py abgedeckt.
    su.execute("INSERT INTO ccm.sending_policies(org_id, undo_seconds) VALUES (%s, 0) "
               "ON CONFLICT (org_id) DO UPDATE SET undo_seconds = 0", (o["org"],))
    o["test_recipients"] = {e.lower() for e in test_recipients}
    return o


def client_for(su, org: str, user_id) -> "object":
    from fastapi.testclient import TestClient

    from ccm import app as A
    tok = secrets.token_urlsafe(32)
    su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
               (hashlib.sha256(tok.encode()).digest(), user_id, org))
    c = TestClient(A.app, base_url="https://testserver")
    c.cookies.set("__Host-ccm", tok)
    c.headers["X-CCM-Request"] = "1"
    return c


def member(su, o: dict, role: str, name: str = "Kollegin"):
    """Weitere Person mit eigener Rolle im Mandanten (realistischer Rollenwechsel ohne den Inhaber herabzustufen)."""
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, %s) RETURNING user_id""",
                     (f"sub-{uuid.uuid4()}", f"{role}-{uuid.uuid4().hex[:6]}@{o['org']}.test", name)).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (o["org"], uid, role))
    return client_for(su, o["org"], uid)


def operator(su):
    """Betreiber-Konsole: eigene Heimat-Organisation, Eintrag in ccm.operators, Sitzung mit MFA (wie test_admin.opc)."""
    home = make_org(su, f"ops-{uuid.uuid4().hex[:6]}")
    su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE org_id = %s", (home["org"],))
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (home["user"],)).fetchone()
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                  VALUES (%s,%s,'E2E-Betrieb','operator_admin','test')""", (u["identity_issuer"], u["identity_subject"]))
    c = client_for(su, home["org"], home["user"])
    su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (home["user"],))
    return c


def public_client():
    """Ohne Sitzung und ohne X-CCM-Request (Mailprogramm/Browser des Empfängers); eigene IP je Client wegen IP-Begrenzung."""
    from fastapi.testclient import TestClient

    from ccm import app as A
    c = TestClient(A.app, base_url="https://testserver")
    c.headers["X-Forwarded-For"] = f"198.51.100.{uuid.uuid4().int % 250 + 1}"
    return c


def path_of(url: str) -> str:
    p = urlparse(url)
    return p.path + (f"?{p.query}" if p.query else "")


# ------------------------------------------------------------------ Resend-Attrappe
class Outbox:
    """Zeichnet jeden Versandversuch auf (Schlüssel, Payload, Idempotency-Key); antwortet wie Resend mit einer ID."""

    def __init__(self):
        self.items: list[dict] = []
        self.fail_for: set[str] = set()      # Adressen, für die Resend 422 antwortet

    def send(self, api_key, payload, idem, transport=None):
        to = sorted(addresses(payload))
        org = next((t["value"] for t in payload.get("tags", []) if t.get("name") == "org"), None)
        item = {"api_key": api_key, "payload": payload, "idem": idem, "to": to, "org": org,
                "id": f"re_e2e_{uuid.uuid4().hex[:16]}"}
        self.items.append(item)
        if set(to) & self.fail_for:
            return "failed", None, "validation_error"
        return "sent", item["id"], None

    def for_org(self, org: str) -> list[dict]:
        return [i for i in self.items if i["org"] == org.replace("-", "_")]

    def to(self, org: str, email: str) -> list[dict]:
        return [i for i in self.for_org(org) if email.lower() in i["to"]]

    def recipients(self, org: str) -> set[str]:
        return {a for i in self.for_org(org) for a in i["to"]}

    def assert_no_duplicates(self):
        keys = [i["idem"] for i in self.items]
        assert len(keys) == len(set(keys)), "derselbe Idempotency-Key wurde zweimal an Resend gegeben"

    def assert_only_test_recipients(self, o: dict):
        """Testmodus: keine einzige Mail an eine Adresse außerhalb der Testempfänger des Mandanten."""
        outside = self.recipients(o["org"]) - o["test_recipients"]
        assert not outside, f"Versand außerhalb der Testempfänger: {sorted(outside)}"


def addresses(payload: dict) -> set[str]:
    out = set()
    for k in ("to", "cc", "bcc"):
        for a in payload.get(k) or []:
            m = _ADDR.search(a)
            out.add((m.group(1) if m else a).strip().lower())
    return out


def clamd_fake(data: bytes):
    return ("infected", "Eicar-Test-Signature") if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in data else ("clean", None)


# ------------------------------------------------------------------ Worker
@contextmanager
def worker_pool():
    """Worker-Runde mit der Rolle ccm_worker (wie im Betrieb), danach wieder der API-Pool."""
    from psycopg_pool import ConnectionPool

    from ccm import db
    old = db._pool
    p = ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    db._pool = p
    try:
        yield
    finally:
        db._pool = old
        p.close()


class Worker:
    """Echte Rundenfunktionen des Workers in Betriebsreihenfolge; Resend und clamd sind ersetzt (monkeypatch)."""

    def __init__(self, su, monkeypatch):
        from ccm import resend, worker
        self.su = su
        self.outbox = Outbox()
        self.orgs: set[str] = set()
        monkeypatch.setattr(resend, "send", self.outbox.send)
        monkeypatch.setattr(worker, "clamd_scan", clamd_fake)
        monkeypatch.setattr(worker, "RPS", 1_000_000.0)        # keine Drosselpause zwischen Jobs im Test

    def watch(self, *orgs: dict):
        for o in orgs:
            self.orgs.add(o["org"])

    def run(self, passes: int = 3):
        from ccm import w_automation, w_campaigns, w_contacts, w_events, worker
        for _ in range(passes):
            # Erkennung ist je Automation auf 20 s gedrosselt, Erinnerungsplanung auf 1/min: für die eigenen Mandanten freigeben
            if self.orgs:
                self.su.execute("UPDATE ccm.automations SET detected_at = NULL WHERE org_id = ANY(%s)", (list(self.orgs),))
            w_events._last_schedule = 0.0
            with worker_pool():
                worker.scan_round()
                w_contacts.system_mail_round()
                w_automation.form_confirm_round()
                w_automation.detect_round()
                w_automation.advance_round()
                w_events.reminder_round()
                w_events.mailing_round()
                w_campaigns.start_due_round()
                worker.send_round()
                w_campaigns.refresh_round()
        return self.outbox


# ------------------------------------------------------------------ Webhook (Svix-Signatur wie Resend)
def webhook(client, typ: str, email_id: str, to: list[str], secret: str = WEBHOOK_SECRET, sign: bool = True, **data):
    body = json.dumps({"type": typ, "created_at": "2026-12-14T10:00:00.000Z",
                       "data": {"email_id": email_id, "to": to, **data}}).encode()
    mid, ts = f"msg_{uuid.uuid4().hex}", str(int(time.time()))
    key = base64.b64decode(secret.split("_", 1)[1])
    sig = base64.b64encode(hmac.new(key, f"{mid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    h = {"svix-id": mid, "svix-timestamp": ts, "svix-signature": f"v1,{sig}" if sign else "v1,AAAA",
         "Content-Type": "application/json"}
    return client.post("/hooks/resend", content=body, headers=h)


# ------------------------------------------------------------------ Kleine API-Bausteine
def idem() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


def ok(r, status: int = 200):
    assert r.status_code == status, f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text[:500]}"
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r


def err(r, status: int, code: str):
    assert r.status_code == status and r.json().get("error") == code, \
        f"{r.request.method} {r.request.url.path}: erwartet {status}/{code}, war {r.status_code} {r.text[:500]}"
    return r.json()


def codes(blockers) -> set[str]:
    return {b["code"] for b in blockers or []}


def new_contact(c, email: str, **kw) -> dict:
    return ok(c.post("/api/contacts", json={"email": email, "relationship": "member", **kw}), 201)


def audit_actions(c, n: int = 100) -> list[dict]:
    return ok(c.get(f"/api/org/audit?limit={n}"))["items"]


def assert_audit_clean(items: list[dict]):
    """Protokoll ohne Adressen (Datenschutzregel aus docs/ENTWICKLUNG.md)."""
    for i in items:
        assert "@" not in json.dumps(i["details"] or {}), i


def csv_rows(content: bytes) -> list[dict]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


def link(text: str, pattern: str) -> str:
    m = re.search(pattern, text)
    assert m, f"Link {pattern!r} nicht gefunden"
    return m.group(0)


def lock_all_orgs(su):
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")
