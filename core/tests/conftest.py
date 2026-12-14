"""Tests gegen eine Wegwerf-Postgres (deploy/test.sh startet sie). Nie gegen die produktive Datenbank:
CCM_TEST_SUPER_DSN muss auf eine Datenbank namens ccm_test zeigen."""
from __future__ import annotations

import os
import pathlib
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

SQL = pathlib.Path(__file__).resolve().parent.parent / "sql"
SUPER = os.environ.get("CCM_TEST_SUPER_DSN", "")


def _dsn(user: str) -> str:
    base = psycopg.conninfo.conninfo_to_dict(SUPER)
    base.update(user=user, password="test")
    return psycopg.conninfo.make_conninfo(**base)


@pytest.fixture(scope="session")
def schema():
    if psycopg.conninfo.conninfo_to_dict(SUPER).get("dbname") != "ccm_test":
        pytest.skip("CCM_TEST_SUPER_DSN zeigt nicht auf ccm_test")
    with psycopg.connect(SUPER, autocommit=True) as c:
        c.execute("DROP SCHEMA IF EXISTS ccm CASCADE")
        for r in ("ccm_owner", "ccm_app", "ccm_worker"):
            c.execute(f"DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{r}') THEN "
                      f"CREATE ROLE {r} {'NOLOGIN' if r == 'ccm_owner' else 'LOGIN'} NOBYPASSRLS; END IF; END$$")
        c.execute("ALTER ROLE ccm_app PASSWORD 'test'")
        c.execute("ALTER ROLE ccm_worker PASSWORD 'test'")
        c.execute("GRANT CREATE ON DATABASE ccm_test TO ccm_owner")
        for f in sorted(SQL.glob("*.sql")):
            c.execute(f.read_text(encoding="utf-8"))
    yield


def connect(user: str):
    return psycopg.connect(_dsn(user), row_factory=dict_row, autocommit=True)


@pytest.fixture()
def su(schema):
    with psycopg.connect(SUPER, row_factory=dict_row, autocommit=True) as c:
        yield c


def make_org(su, org: str, mode: str = "internal_only", stage: int = 1) -> dict:
    su.execute("""INSERT INTO ccm.orgs(org_id, name, display_name, status, sending_mode) VALUES (%s,%s,%s,'active',%s)""",
               (org, org, org, mode if mode != "live" else "locked"))
    if mode == "live":
        su.execute("UPDATE ccm.orgs SET sending_mode='live', live_approved_by='test', live_approved_at=now() WHERE org_id=%s", (org,))
    su.execute("INSERT INTO ccm.org_limits(org_id, warmup_stage) VALUES (%s,%s)", (org, stage))
    sid = su.execute("""INSERT INTO ccm.sender_identities(org_id, from_name, from_email, reply_to, domain, provider_team, domain_status,
                                                          api_key_enc, is_default)
                        VALUES (%s,'Test',%s,%s,%s,'t','verified','\\x01','t') RETURNING sender_id""",
                     (org, f"hallo@notify.{org}.test", f"hallo@{org}.test", f"notify.{org}.test")).fetchone()["sender_id"]
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, 'U') RETURNING user_id""",
                     (f"sub-{org}-{uuid.uuid4()}", f"u@{org}.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,'owner','test')", (org, uid))
    return {"org": org, "user": uid, "sender": sid}


def contact(su, org: str, email: str, relationship: str | None = "member", tags=()) -> uuid.UUID:
    return su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, tags)
                         VALUES (%s,%s,%s,'Lan',%s,%s) RETURNING contact_id""",
                      (org, email, email.lower(), relationship, list(tags))).fetchone()["contact_id"]


def add_test_recipient(su, org: str, email: str):
    su.execute("INSERT INTO ccm.test_recipients(org_id, email_norm, added_by) VALUES (%s,%s,'test')", (org, email.lower()))


@pytest.fixture()
def orgs(su):
    tag = uuid.uuid4().hex[:6]
    return make_org(su, f"a-{tag}"), make_org(su, f"b-{tag}")


# ------------------------------------------------------------------ HTTP-Tests gegen die echte App (Testdatenbank)
@pytest.fixture()
def api(su):
    """api(org_dict, role='owner') -> TestClient mit gültiger Sitzung (Cookie + CSRF-Header) für diesen Mandanten."""
    import hashlib
    import secrets
    os.environ.setdefault("CCM_DB_DSN", _dsn("ccm_app"))
    from fastapi.testclient import TestClient
    from ccm import app as A
    clients = []

    def make(o: dict, role: str = "owner"):
        su.execute("UPDATE ccm.memberships SET role = %s WHERE org_id = %s AND user_id = %s", (role, o["org"], o["user"]))
        tok = secrets.token_urlsafe(32)
        su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
                   (hashlib.sha256(tok.encode()).digest(), o["user"], o["org"]))
        c = TestClient(A.app, base_url="https://testserver")
        c.cookies.set("__Host-ccm", tok)
        c.headers["X-CCM-Request"] = "1"
        clients.append(c)
        return c
    yield make
    for c in clients:
        c.close()


# ------------------------------------------------------------------ Vertragsprüfung (tests/contract, docs/API-VERTRAG.md)
# Rein beobachtend: jeder TestClient zeichnet Anfragen/Antworten auf; die Auswertung läuft als letzter Test.
from .contract import recorder as _contract_recorder  # noqa: E402
from .contract.plugin import pytest_collection_modifyitems, pytest_terminal_summary  # noqa: E402,F401

_contract_recorder.install()
