"""Pflichttests vor jeder Freigabe: Mandantentrennung, Klassifizierung, Limits, Idempotenz je Sendeaktion und je Job,
Webhook-Doppelte und Sperrliste."""
from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from .conftest import add_test_recipient, connect, contact


def as_app(org: str | None):
    c = connect("ccm_app")
    if org:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return c


def draft(su, o, mode="individual", classification="regular", declaration=True, contacts=(), to=()):
    return su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                                  recipient_contact_ids, to_addrs)
                         VALUES (%s,%s,%s,%s,%s,'Hello','<p>Hi {{first_name}}</p>',%s,%s) RETURNING message_id, version""",
                      (o["org"], o["user"], mode, classification, declaration, list(contacts),
                       json.dumps([{"email": e} for e in to]))).fetchone()


def enqueue(c, o, m, n, idem=None, cls="regular", fp=b"fp"):
    return c.execute("SELECT ccm.enqueue_message(%s,%s,%s,%s,%s,%s,%s,%s,NULL) AS r",
                     (o["org"], o["user"], m["message_id"], idem or uuid.uuid4(), m["version"], n, cls, fp)).fetchone()["r"]


# ------------------------------------------------------------------ Mandantentrennung
def test_rls_hides_other_tenant(su, orgs):
    a, b = orgs
    contact(su, a["org"], "x@a.test")
    contact(su, b["org"], "y@b.test")
    with as_app(a["org"]) as c:
        emails = {r["email"] for r in c.execute("SELECT email FROM ccm.contacts").fetchall()}
        assert emails == {"x@a.test"}
        assert c.execute("SELECT count(*) AS n FROM ccm.orgs").fetchone()["n"] == 1
    with as_app(None) as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.contacts").fetchone()["n"] == 0


def test_rls_blocks_cross_tenant_write(su, orgs):
    a, b = orgs
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("INSERT INTO ccm.contacts(org_id, email, email_norm) VALUES (%s,'z@b.test','z@b.test')", (b["org"],))
    bid = contact(su, b["org"], "w@b.test")
    with as_app(a["org"]) as c:
        assert c.execute("UPDATE ccm.contacts SET first_name='X' WHERE contact_id=%s", (bid,)).rowcount == 0
        assert c.execute("DELETE FROM ccm.contacts WHERE contact_id=%s", (bid,)).rowcount == 0


def test_app_cannot_read_secrets_or_change_state(su, orgs):
    a, _ = orgs
    with as_app(a["org"]) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT api_key_enc FROM ccm.sender_identities")
    m = draft(su, a, contacts=[])
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE ccm.messages SET state='queued' WHERE message_id=%s", (m["message_id"],))
    with as_app(a["org"]) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE ccm.orgs SET sending_mode='live'")


def test_enqueue_other_tenant_message_not_found(su, orgs):
    a, b = orgs
    cid = contact(su, b["org"], "t@b.test")
    add_test_recipient(su, b["org"], "t@b.test")
    m = draft(su, b, contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="ccm:not_found"):
        enqueue(c, a, m, 1)


# ------------------------------------------------------------------ Klassifizierung und Regeln
def test_marketing_locked(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "m@a.test")
    add_test_recipient(su, a["org"], "m@a.test")
    m = draft(su, a, classification="marketing", contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="ccm:marketing_locked"):
        enqueue(c, a, m, 1, cls="marketing")


def test_individual_requires_declaration_and_relationship(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "n@a.test", relationship=None)
    add_test_recipient(su, a["org"], "n@a.test")
    m = draft(su, a, declaration=False, contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="declaration_required"):
        enqueue(c, a, m, 1)
    m = draft(su, a, declaration=True, contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="relationship_missing"):
        enqueue(c, a, m, 1)


def test_internal_only_blocks_non_test_recipient(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "ext@a.test")
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="recipient_not_allowed_in_test_mode"):
        enqueue(c, a, m, 1)


def test_locked_mode_blocks(su, orgs):
    a, _ = orgs
    su.execute("UPDATE ccm.orgs SET sending_mode='locked' WHERE org_id=%s", (a["org"],))
    cid = contact(su, a["org"], "l@a.test")
    add_test_recipient(su, a["org"], "l@a.test")
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="ccm:sending_locked"):
        enqueue(c, a, m, 1)


def test_daily_cap(su, orgs):
    a, _ = orgs
    su.execute("UPDATE ccm.org_limits SET contract_daily_cap=2 WHERE org_id=%s", (a["org"],))
    ids = []
    for i in range(3):
        e = f"cap{i}@a.test"
        ids.append(contact(su, a["org"], e))
        add_test_recipient(su, a["org"], e)
    m = draft(su, a, contacts=ids)
    with as_app(a["org"]) as c, pytest.raises(psycopg.Error, match="ccm:limit_reached"):
        enqueue(c, a, m, 3)


# ------------------------------------------------------------------ Idempotenz
def test_idempotent_replay_and_conflicts(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "i@a.test")
    add_test_recipient(su, a["org"], "i@a.test")
    m1, m2 = draft(su, a, contacts=[cid]), draft(su, a, contacts=[cid])
    key = uuid.uuid4()
    with as_app(a["org"]) as c:
        assert enqueue(c, a, m1, 1, idem=key)["replay"] is False
        assert enqueue(c, a, m1, 1, idem=key)["replay"] is True           # Doppelklick/Netzwerkwiederholung
        with pytest.raises(psycopg.Error, match="idempotency_key_reused"):
            enqueue(c, a, m2, 1, idem=key)                                  # anderer Entwurf, gleicher Schlüssel
        with pytest.raises(psycopg.Error, match="already_sent"):
            enqueue(c, a, m1, 1)                                            # neuer Schlüssel, schon versendet
    jobs = su.execute("SELECT count(*) AS n FROM ccm.send_jobs WHERE message_id=%s", (m1["message_id"],)).fetchone()["n"]
    assert jobs == 1


def test_job_retry_keeps_provider_key_and_ignores_late_results(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "j@a.test")
    add_test_recipient(su, a["org"], "j@a.test")
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c:
        enqueue(c, a, m, 1)
    with connect("ccm_worker") as w:
        j1 = [r for r in w.execute("SELECT * FROM ccm.claim_jobs(50,'1 minute')").fetchall() if r["message_id"] == m["message_id"]][0]
        w.execute("SELECT ccm.job_result(%s,'retry',NULL,'http_500',now())", (j1["job_id"],))
        j2 = [r for r in w.execute("SELECT * FROM ccm.claim_jobs(50,'1 minute')").fetchall() if r["message_id"] == m["message_id"]][0]
        assert j2["provider_key"] == j1["provider_key"] == f"ccm-{j1['job_id']}"
        w.execute("SELECT ccm.job_result(%s,'sent','re_1',NULL,NULL)", (j2["job_id"],))
        w.execute("SELECT ccm.job_result(%s,'failed',NULL,'late',NULL)", (j2["job_id"],))   # verspätet: ignoriert
    s = su.execute("SELECT status, provider_email_id FROM ccm.send_jobs WHERE job_id=%s", (j1["job_id"],)).fetchone()
    assert s == {"status": "sent", "provider_email_id": "re_1"}
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id=%s", (m["message_id"],)).fetchone()["state"] == "sent"


def test_failed_job_releases_quota(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "q@a.test")
    add_test_recipient(su, a["org"], "q@a.test")
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c:
        enqueue(c, a, m, 1)
        before = c.execute("SELECT used_today FROM ccm.effective_limits(%s)", (a["org"],)).fetchone()["used_today"]
    with connect("ccm_worker") as w:
        j = [r for r in w.execute("SELECT * FROM ccm.claim_jobs(50,'1 minute')").fetchall() if r["message_id"] == m["message_id"]][0]
        w.execute("SELECT ccm.job_result(%s,'failed',NULL,'validation_error',NULL)", (j["job_id"],))
    with as_app(a["org"]) as c:
        after = c.execute("SELECT used_today FROM ccm.effective_limits(%s)", (a["org"],)).fetchone()["used_today"]
    assert after == before - 1


# ------------------------------------------------------------------ Webhook
def test_webhook_dedupe_and_suppression(su, orgs):
    a, _ = orgs
    cid = contact(su, a["org"], "bounce@a.test")
    add_test_recipient(su, a["org"], "bounce@a.test")
    m = draft(su, a, contacts=[cid])
    with as_app(a["org"]) as c:
        enqueue(c, a, m, 1)
    with connect("ccm_worker") as w:
        j = [r for r in w.execute("SELECT * FROM ccm.claim_jobs(50,'1 minute')").fetchall() if r["message_id"] == m["message_id"]][0]
        w.execute("SELECT ccm.job_result(%s,'sent','re_b',NULL,NULL)", (j["job_id"],))
    with connect("ccm_app") as c:
        args = ("msg_1", "email.bounced", "re_b", None, ["bounce@a.test"], True, "mailbox does not exist")
        assert c.execute("SELECT ccm.ingest_event(%s,%s,%s,%s,%s,%s,%s) AS f", args).fetchone()["f"] is True
        assert c.execute("SELECT ccm.ingest_event(%s,%s,%s,%s,%s,%s,%s) AS f", args).fetchone()["f"] is False
    st = su.execute("SELECT status FROM ccm.message_recipients WHERE job_id=%s", (j["job_id"],)).fetchone()["status"]
    assert st == "bounced"
    m2 = draft(su, a, contacts=[cid])
    rc = su.execute("SELECT suppressed FROM ccm.resolve_recipients(%s,%s)", (a["org"], m2["message_id"])).fetchone()
    assert rc["suppressed"] is True


# ------------------------------------------------------------------ Posteingang
def test_inbound_routing_only_enabled_and_unambiguous(su, orgs):
    a, b = orgs
    dom_a = f"notify.{a['org']}.test"
    args = lambda eid, to: (eid, to, "sender@ext.test", "Ext", "Hello", None)
    with connect("ccm_app") as c:
        q = "SELECT ccm.inbound_receive(%s,%s,%s,%s,%s,%s) AS n"
        assert c.execute(q, args("in_1", [f"hallo@{dom_a}"])).fetchone()["n"] == 0          # Posteingang aus
        su.execute("UPDATE ccm.orgs SET inbox_enabled = true WHERE org_id = %s", (a["org"],))
        assert c.execute(q, args("in_2", [f"hallo@{dom_a}"])).fetchone()["n"] == 1
        assert c.execute(q, args("in_2", [f"hallo@{dom_a}"])).fetchone()["n"] == 0          # Doppel
        assert c.execute(q, args("in_3", ["x@unknown.test"])).fetchone()["n"] == 0          # fremde Domain
    # Domain zweier Mandanten: nichts speichern
    su.execute("""INSERT INTO ccm.sender_identities(org_id, from_name, from_email, domain, provider_team)
                  VALUES (%s,'X',%s,%s,'t')""", (b["org"], f"other@{dom_a}", dom_a))
    with connect("ccm_app") as c:
        assert c.execute("SELECT ccm.inbound_receive(%s,%s,%s,%s,%s,%s) AS n",
                         ("in_4", [f"hallo@{dom_a}"], "s@ext.test", None, "x", None)).fetchone()["n"] == 0
    with as_app(b["org"]) as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.inbound_messages").fetchone()["n"] == 0
    with as_app(a["org"]) as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.inbound_messages").fetchone()["n"] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE ccm.inbound_messages SET subject = 'x'")
