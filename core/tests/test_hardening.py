"""Strang Härtung (Migration 200, r_hardening.py, w_hardening.py): Mandantentrennung als Invariante, Reputationswächter,
kompromittierte Konten, Versuchsprotokoll, Dead-Letter, Betreiber-API, Mandanten-API, Rechtsvorgaben Marketing (T1, T2, T4, T5, T7),
Anmelde-/Webhook-Begrenzung, MFA-Pflicht über amr, Anhangsrichtlinie beim Weiterleiten."""
from __future__ import annotations

import hashlib
import json
import uuid

import psycopg
import pytest

from .conftest import connect, make_org
from .test_contract_coverage import member, noperm, unrecorded  # noqa: F401 (Fixture)
from .test_mailbox import att, conversation, sent_message


def h(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


def new_org(su, prefix: str = "hd", mode: str = "internal_only") -> dict:
    return make_org(su, f"{prefix}-{uuid.uuid4().hex[:10]}", mode=mode)


def make_operator(su, o: dict, role: str = "operator_admin", mfa: bool = True):
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                  VALUES (%s,%s,'Op',%s,'test')""", (u["identity_issuer"], u["identity_subject"], role))
    su.execute("UPDATE ccm.sessions SET mfa = %s WHERE user_id = %s", (mfa, o["user"]))


@pytest.fixture()
def op(su, api):
    def make(role: str = "operator_admin", mfa: bool = True):
        o = new_org(su, "op")
        c = api(o, "viewer")
        make_operator(su, o, role, mfa)
        return c
    return make


def message(su, o: dict, n: int, status: str = "delivered", ago: str = "2 hours", queued_by=None, job_status: str = "sent",
            detail: str | None = None, first_attempt: str | None = None) -> tuple:
    """Gesendete Nachricht mit n Empfängern (ein Job je Nachricht). -> (message_id, job_id)"""
    mid = su.execute(f"""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, sender_id, queued_by, queued_at)
                         VALUES (%s,%s,'conversation','regular','sent','S',%s,%s, now() - interval '{ago}') RETURNING message_id""",
                     (o["org"], o["user"], o["sender"], queued_by)).fetchone()["message_id"]
    jid = su.execute(f"""INSERT INTO ccm.send_jobs(org_id, message_id, kind, status, attempts, provider_email_id, sent_at, first_attempt_at,
                                                    last_error, created_at)
                         VALUES (%s,%s,'conversation',%s,1,%s, CASE WHEN %s = 'sent' THEN now() - interval '{ago}' END,
                                 now() - interval '{first_attempt or ago}', %s, now() - interval '{ago}') RETURNING job_id""",
                     (o["org"], mid, job_status, uuid.uuid4().hex, job_status, None if job_status == "sent" else "provider_error")
                     ).fetchone()["job_id"]
    for i in range(n):
        su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, status, detail)
                      VALUES (%s,%s,%s,%s,%s,'to',%s,%s)""", (o["org"], mid, jid, f"r{i}@ext{i % 3}.test", f"r{i}@ext{i % 3}.test", status, detail))
    return mid, jid


def worker_call(fn: str):
    with connect("ccm_worker") as w:
        return w.execute(f"SELECT ccm.{fn}() AS n").fetchone()["n"]


# =====================================================================================================
# 1  Invarianten der Mandantentrennung und Rechte (schlägt bei künftigen Tabellen/Funktionen ohne Schutz fehl)
# =====================================================================================================
def test_rls_forced_on_every_org_table(su):
    rows = su.execute("""
        SELECT c.relname, c.relrowsecurity AS rls, c.relforcerowsecurity AS force,
               (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'ccm' AND c.relkind IN ('r', 'p')
           AND EXISTS (SELECT 1 FROM information_schema.columns i
                        WHERE i.table_schema = 'ccm' AND i.table_name = c.relname AND i.column_name = 'org_id')""").fetchall()
    assert len(rows) > 50
    no_rls = [r["relname"] for r in rows if not (r["rls"] and r["force"] and r["policies"] > 0)]
    # Ohne RLS nur Systemtabellen, auf die ccm_app/ccm_worker KEIN Tabellenrecht haben (Zugriff nur über geprüfte
    # SECURITY DEFINER-Funktionen): sessions, memberships (Anmeldung, Organisationswahl), audit (Hash-Kette über alle
    # Mandanten), delivery_events (Webhook-Eingang vor der Zuordnung). Jede andere Tabelle mit org_id braucht RLS FORCE.
    allowed = {"sessions", "memberships", "audit", "delivery_events"}
    assert set(no_rls) <= allowed, f"Tabellen mit org_id ohne RLS FORCE/Policy: {sorted(set(no_rls) - allowed)}"
    for t in no_rls:
        for role in ("ccm_app", "ccm_worker"):
            priv = su.execute("SELECT has_table_privilege(%s, %s, 'SELECT,INSERT,UPDATE,DELETE') AS p", (role, f"ccm.{t}")).fetchone()["p"]
            assert not priv, f"{role} hat direktes Tabellenrecht auf ccm.{t} ohne RLS"


def test_app_roles_cannot_bypass_rls(su):
    for r in su.execute("SELECT rolname, rolbypassrls, rolsuper FROM pg_roles WHERE rolname IN ('ccm_app','ccm_worker')").fetchall():
        assert not r["rolbypassrls"] and not r["rolsuper"], r
    owned = su.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                           WHERE n.nspname = 'ccm' AND pg_get_userbyid(c.relowner) IN ('ccm_app','ccm_worker')""").fetchall()
    assert owned == []


def test_security_definer_functions(su):
    rows = su.execute("""SELECT p.oid::regprocedure::text AS sig, p.proconfig, has_function_privilege('public', p.oid, 'EXECUTE') AS pub
                           FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                          WHERE n.nspname = 'ccm' AND p.prosecdef""").fetchall()
    assert len(rows) > 100
    no_path = [r["sig"] for r in rows if not any(c.startswith("search_path=") for c in (r["proconfig"] or []))]
    assert no_path == [], f"SECURITY DEFINER ohne festen search_path: {no_path}"
    public = [r["sig"] for r in rows if r["pub"]]
    assert public == [], f"SECURITY DEFINER für PUBLIC ausführbar: {public}"


def test_new_tables_are_tenant_isolated(su, orgs):
    a, b = orgs
    for o in (a, b):
        su.execute("INSERT INTO ccm.send_blocks(org_id, user_id, reason, blocked_by) VALUES (%s,%s,'operator','test')", (o["org"], o["user"]))
    with connect("ccm_app") as c:
        assert c.execute("SELECT count(*) AS n FROM ccm.send_blocks").fetchone()["n"] == 0          # ohne Mandant: nichts
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (a["org"],))
        assert {r["org_id"] for r in c.execute("SELECT org_id FROM ccm.send_blocks").fetchall()} == {a["org"]}
        with pytest.raises(psycopg.Error):
            c.execute("UPDATE ccm.send_blocks SET released_at = now(), released_by = 'x'")   # schreiben nur über Funktionen
    with connect("ccm_app") as c, pytest.raises(psycopg.Error):
        c.execute("SELECT * FROM ccm.security_events")                         # kein Leserecht für die App
    su.execute("DELETE FROM ccm.send_blocks WHERE org_id IN (%s,%s)", (a["org"], b["org"]))


# =====================================================================================================
# 2  Versuchsprotokoll und inhaltsfreies Zustellprotokoll
# =====================================================================================================
def test_attempt_log_and_delivery_log(su, api, op, orgs):
    a, b = orgs
    mid, jid = message(su, a, 2, status="bounced", detail="550 5.1.1 <r0@ext0.test> user unknown")
    su.execute("UPDATE ccm.send_jobs SET status = 'queued', attempts = 0 WHERE job_id = %s", (jid,))
    su.execute("UPDATE ccm.send_jobs SET status = 'sending', attempts = 1 WHERE job_id = %s", (jid,))
    su.execute("UPDATE ccm.send_jobs SET status = 'queued', last_error = 'timeout from mx@evil.test' WHERE job_id = %s", (jid,))
    su.execute("UPDATE ccm.send_jobs SET status = 'sending', attempts = 2 WHERE job_id = %s", (jid,))
    su.execute("UPDATE ccm.send_jobs SET status = 'sent', last_error = NULL WHERE job_id = %s", (jid,))
    ev = [r["event"] for r in su.execute("SELECT event FROM ccm.send_attempts WHERE job_id = %s ORDER BY id", (jid,)).fetchall()]
    assert ev == ["claimed", "retry", "claimed", "sent"]
    assert "[address]" in su.execute("SELECT error FROM ccm.send_attempts WHERE job_id = %s AND event = 'retry'", (jid,)).fetchone()["error"]

    # Mandant: volle Adressen der eigenen Nachricht, aber ohne Inhalt
    r = api(a).get(f"/api/messages/{mid}/delivery-log")
    assert r.status_code == 200, r.text
    d = r.json()
    assert "org_id" not in d and "subject" not in json.dumps(d) and "body" not in d
    job = d["jobs"][0]
    assert job["message_id_header"] == f"<ccm-{jid}@notify.{a['org']}.test>"
    assert {x["recipient"] for x in job["recipients"]} == {"r0@ext0.test", "r1@ext1.test"}
    assert all("@" not in (x["detail"] or "") for x in job["recipients"])
    assert [x["event"] for x in job["attempt_log"]] == ["claimed", "retry", "claimed", "sent"]
    assert api(b).get(f"/api/messages/{mid}/delivery-log").status_code == 404                 # fremder Mandant
    assert api(a).get(f"/api/messages/{uuid.uuid4()}/delivery-log").status_code == 404

    # Betreiber: Empfänger nur als Domain
    o = op("operator_readonly")
    r = o.get(f"/api/admin/delivery/messages/{mid}")
    assert r.status_code == 200, r.text
    rc = r.json()["jobs"][0]["recipients"]
    assert all(x["recipient"] is None for x in rc) and {x["domain"] for x in rc} == {"ext0.test", "ext1.test"}
    assert r.json()["org_id"] == a["org"]
    assert o.get(f"/api/admin/delivery/messages/{uuid.uuid4()}").status_code == 404
    assert api(a).get(f"/api/admin/delivery/messages/{mid}").status_code == 404               # kein Betreiber


def test_delivery_log_permission(su, api, orgs, noperm):
    a, _ = orgs
    mid, _ = message(su, a, 1)
    r = noperm(a).get(f"/api/messages/{mid}/delivery-log")
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


# =====================================================================================================
# 3  Betreiber: Zugriff, Warteschlangen, Dead-Letter, Statistik
# =====================================================================================================
def test_operator_access_rules(su, api, op, orgs):
    a, _ = orgs
    assert api(a).get("/api/admin/queues").status_code == 404                     # kein Betreiber
    r = op(mfa=False).get("/api/admin/queues")
    assert r.status_code == 403 and r.json()["error"] == "mfa_required"
    ro = op("operator_readonly")
    r = ro.post("/api/admin/security/blocks", json={"org_id": a["org"], "user_id": str(a["user"]), "reason": "Verdacht Konto"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    r = op().post("/api/admin/security/blocks", json={"org_id": a["org"], "user_id": str(a["user"])})
    assert r.status_code == 422 and r.json()["details"]["fields"]["reason"] == "required"


def test_queues_dead_letter_and_requeue(su, op, orgs):
    a, _ = orgs
    o = op()
    mid, jid = message(su, a, 1, status="failed", job_status="failed", first_attempt="1 hour", ago="1 hour")
    su.execute("UPDATE ccm.messages SET state = 'failed' WHERE message_id = %s", (mid,))
    _, old = message(su, a, 1, status="failed", job_status="failed", first_attempt="2 days", ago="2 days")
    _, unk = message(su, a, 1, status="unknown", job_status="unknown")
    r = o.get("/api/admin/queues")
    assert r.status_code == 200, r.text
    q = {x["stream"]: x for x in r.json()["items"]}
    assert set(q) == {"transactional", "marketing", "system", "events", "webmail", "inbound"}
    assert q["transactional"]["dead_letter"] >= 3 and q["transactional"]["requeue_supported"] is True
    servers = {s["server"]: s for s in r.json()["mail_servers"]}
    assert servers["mailserver"]["status"] in ("not_configured", "queue_not_monitored")

    r = o.get("/api/admin/queues/dead-letter", params={"stream": "transactional", "org_id": a["org"], "limit": 2})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 2 and r.json()["next_cursor"]
    r2 = o.get("/api/admin/queues/dead-letter", params={"stream": "transactional", "org_id": a["org"], "cursor": r.json()["next_cursor"]})
    allx = {x["id"]: x for x in items + r2.json()["items"]}
    assert allx[str(jid)]["requeueable"] is True and allx[str(old)]["requeueable"] is False and allx[str(unk)]["requeueable"] is False
    assert o.get("/api/admin/queues/dead-letter", params={"stream": "nope"}).status_code == 422

    base = "/api/admin/queues/dead-letter"
    r = o.post(f"{base}/transactional/{jid}/requeue", json={"reason": "Anbieterstörung behoben"})
    assert r.status_code == 200 and r.json()["requeued"] is True, r.text
    j = su.execute("SELECT status, attempts FROM ccm.send_jobs WHERE job_id = %s", (jid,)).fetchone()
    assert (j["status"], j["attempts"]) == ("queued", 0)
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()["state"] == "sending"
    assert su.execute("SELECT status FROM ccm.message_recipients WHERE job_id = %s", (jid,)).fetchone()["status"] == "queued"
    for path, reason in ((f"{base}/transactional/{old}/requeue", "idempotency_window_expired"),
                         (f"{base}/transactional/{unk}/requeue", "not_failed"),
                         (f"{base}/marketing/{uuid.uuid4()}/requeue", "not_requeueable")):
        r = o.post(path, json={"reason": "Versuch erneut"})
        assert r.status_code == 409 and r.json()["details"]["reason"] == reason, (path, r.text)
    assert o.post(f"{base}/transactional/{uuid.uuid4()}/requeue", json={"reason": "Versuch erneut"}).status_code == 404
    assert o.post(f"{base}/bogus/{uuid.uuid4()}/requeue", json={"reason": "Versuch erneut"}).status_code == 404
    acts = [r["action"] for r in su.execute("SELECT action FROM ccm.audit WHERE action LIKE 'operator.%%queue%%' OR action = 'queue.requeue'"
                                            " ORDER BY id DESC LIMIT 5").fetchall()]
    assert acts, "Betreiberhandlung nicht protokolliert"


def test_delivery_stats(su, op, orgs):
    a, _ = orgs
    message(su, a, 4, status="delivered")
    message(su, a, 1, status="bounced")
    message(su, a, 1, status="delayed")
    o = op("operator_support")
    r = o.get("/api/admin/delivery/stats", params={"days": 7, "org_id": a["org"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["group_by"] == "day" and len(d["items"]) == 7
    tot = {k: sum(x[k] for x in d["items"]) for k in ("sent", "delivered", "bounced", "deferred")}
    assert tot == {"sent": 6, "delivered": 4, "bounced": 1, "deferred": 1}
    r = o.get("/api/admin/delivery/stats", params={"group_by": "stream", "stream": "transactional", "org_id": a["org"]})
    assert [x["key"] for x in r.json()["items"]] == ["transactional"]
    r = o.get("/api/admin/delivery/stats", params={"group_by": "domain", "org_id": a["org"]})
    assert r.json()["items"][0]["key"] == f"notify.{a['org']}.test"
    assert o.get("/api/admin/delivery/stats", params={"group_by": "org"}).status_code == 200
    assert o.get("/api/admin/delivery/stats", params={"group_by": "week"}).status_code == 422
    assert o.get("/api/admin/delivery/stats", params={"days": 0}).status_code == 422
    q = o.get("/api/admin/quality", params={"days": 7}).json()
    assert {x["stream"] for x in q["by_stream"]} == {"transactional", "marketing"}


# =====================================================================================================
# 4  Reputationswächter: nur Marketing pausieren, transaktional nur warnen
# =====================================================================================================
def campaign_jobs(su, o: dict, n: int, bounced: int, status: str = "sending") -> uuid.UUID:
    cid = su.execute("""INSERT INTO ccm.campaigns(org_id, name, subject, body_html, status, created_by, started_at, queued_by)
                        VALUES (%s,'C','S','<p>x</p>',%s,%s,now(),%s) RETURNING campaign_id""",
                     (o["org"], status, o["user"], o["user"])).fetchone()["campaign_id"]
    for i in range(n):
        jid = su.execute("""INSERT INTO ccm.send_jobs(org_id, campaign_id, kind, recipient_norm, status, attempts, sent_at)
                            VALUES (%s,%s,'campaign',%s,'sent',1,now() - interval '3 hours') RETURNING job_id""",
                         (o["org"], cid, f"m{i}@ext.test")).fetchone()["job_id"]
        su.execute("""INSERT INTO ccm.message_recipients(org_id, campaign_id, job_id, email, email_norm, role, status)
                      VALUES (%s,%s,%s,%s,%s,'individual',%s)""",
                   (o["org"], cid, jid, f"m{i}@ext.test", f"m{i}@ext.test", "bounced" if i < bounced else "delivered"))
    return cid


def test_reputation_watch_pauses_only_marketing(su, api, op):
    o = new_org(su, "rep", mode="live")
    cid = campaign_jobs(su, o, 60, 6)                         # 10 % Bounce im Marketing
    message(su, o, 60, status="bounced")                      # transaktional schlecht: nur Warnung
    assert worker_call("hard_reputation_watch") >= 2
    p = su.execute("SELECT * FROM ccm.reputation_pauses WHERE org_id = %s AND released_at IS NULL", (o["org"],)).fetchone()
    assert p and p["reason"] == "bounce_rate" and p["campaigns_paused"] == 1
    c = su.execute("SELECT status, paused_reason FROM ccm.campaigns WHERE campaign_id = %s", (cid,)).fetchone()
    assert (c["status"], c["paused_reason"]) == ("paused", "reputation")
    assert su.execute("SELECT paused_reason FROM ccm.org_limits WHERE org_id = %s", (o["org"],)).fetchone()["paused_reason"] is None
    kinds = {r["kind"] for r in su.execute("SELECT kind FROM ccm.security_events WHERE org_id = %s", (o["org"],)).fetchall()}
    assert {"marketing_paused", "transactional_quality_warning"} <= kinds
    with pytest.raises(psycopg.Error) as e:                   # Fortsetzen gesperrt
        su.execute("UPDATE ccm.campaigns SET status = 'sending' WHERE campaign_id = %s", (cid,))
    assert "marketing_locked" in str(e.value)
    worker_call("hard_reputation_watch")                      # dedupliziert: keine zweite Pause/Meldung
    assert su.execute("SELECT count(*) AS n FROM ccm.security_events WHERE org_id = %s", (o["org"],)).fetchone()["n"] == len(kinds)

    # Mandant sieht die Pause; Betreiber sieht und hebt sie auf
    r = api(o).get("/api/org/security/sending")
    assert r.status_code == 200 and r.json()["marketing_pause"]["reason"] == "bounce_rate"
    ad = op()
    r = ad.get("/api/admin/reputation", params={"org_id": o["org"]})
    assert r.status_code == 200, r.text
    it = r.json()["items"][0]
    assert it["marketing_pause"]["paused_by"] == "system" and {w["window"] for w in it["windows"]} == {"24h", "7d"}
    assert ad.get("/api/admin/reputation").status_code == 200
    r = ad.post(f"/api/admin/reputation/{o['org']}/marketing/release", json={"reason": "Liste bereinigt"})
    assert r.status_code == 200 and r.json()["note"] == "paused_campaigns_stay_paused", r.text
    assert ad.post(f"/api/admin/reputation/{o['org']}/marketing/release", json={"reason": "Liste bereinigt"}).status_code == 409
    su.execute("UPDATE ccm.campaigns SET status = 'sending' WHERE campaign_id = %s", (cid,))     # wieder erlaubt
    r = ad.post(f"/api/admin/reputation/{o['org']}/marketing/pause", json={"reason": "Beschwerden gemeldet"})
    assert r.status_code == 200 and r.json()["action"] == "pause"
    assert ad.post(f"/api/admin/reputation/{o['org']}/marketing/pause", json={"reason": "Beschwerden gemeldet"}).status_code == 409
    assert ad.post("/api/admin/reputation/no-such-org/marketing/pause", json={"reason": "Beschwerden gemeldet"}).status_code == 404


# =====================================================================================================
# 5  Kompromittierte Konten: Sperre, Durchsetzung, Entsperren nur durch Admin/Betreiber
# =====================================================================================================
def test_compromise_block_and_release(su, api, op):
    o = new_org(su, "cmp", mode="live")
    message(su, o, 40, status="bounced", queued_by=o["user"], ago="3 hours")       # 40 von 40 fehlgeschlagen
    qmid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, sender_id, queued_by, queued_at)
                         VALUES (%s,%s,'conversation','regular','queued','Q',%s,%s,now()) RETURNING message_id""",
                      (o["org"], o["user"], o["sender"], o["user"])).fetchone()["message_id"]
    qj = su.execute("INSERT INTO ccm.send_jobs(org_id, message_id, kind) VALUES (%s,%s,'conversation') RETURNING job_id",
                    (o["org"], qmid)).fetchone()["job_id"]
    su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role)
                  VALUES (%s,%s,%s,'q@ext.test','q@ext.test','to')""", (o["org"], qmid, qj))
    assert worker_call("hard_compromise_watch") >= 1
    b = su.execute("SELECT * FROM ccm.send_blocks WHERE user_id = %s AND released_at IS NULL", (o["user"],)).fetchone()
    assert b and b["reason"] == "bad_recipients" and b["metrics"]["cancelled_jobs"] == 1
    assert su.execute("SELECT status FROM ccm.send_jobs WHERE job_id = %s", (qj,)).fetchone()["status"] == "cancelled"
    assert su.execute("SELECT 1 FROM ccm.audit WHERE action = 'security.send_blocked' AND org_id = %s", (o["org"],)).fetchone()
    # Einreihen gesperrt
    d = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, subject, sender_id)
                      VALUES (%s,%s,'conversation','regular','D',%s) RETURNING message_id""", (o["org"], o["user"], o["sender"])).fetchone()
    with pytest.raises(psycopg.Error) as e:
        su.execute("UPDATE ccm.messages SET state = 'queued', queued_by = %s WHERE message_id = %s", (o["user"], d["message_id"]))
    assert "sending_locked" in str(e.value)

    owner = api(o)
    r = owner.get("/api/org/security/sending")
    assert r.status_code == 200 and r.json()["blocks"][0]["active"] is True and "org_id" not in r.json()["blocks"][0]
    r = owner.post(f"/api/org/security/blocks/{b['block_id']}/release", json={"reason": "Ich war das selbst"})
    assert r.status_code == 403 and r.json()["details"]["reason"] == "self_release"
    admin_uid = member(su, o["org"], "admin")
    adm = api({"org": o["org"], "user": admin_uid}, "admin")
    assert adm.post(f"/api/org/security/blocks/{b['block_id']}/release", json={}).status_code == 422
    r = adm.post(f"/api/org/security/blocks/{b['block_id']}/release", json={"reason": "Passwort geändert, geprüft"})
    assert r.status_code == 200 and r.json()["active"] is False and r.json()["released_by"] == "org_admin", r.text
    r = adm.post(f"/api/org/security/blocks/{b['block_id']}/release", json={"reason": "Passwort geändert, geprüft"})
    assert r.status_code == 409
    assert adm.post(f"/api/org/security/blocks/{uuid.uuid4()}/release", json={"reason": "unbekannt xx"}).status_code == 404
    viewer = api({"org": o["org"], "user": member(su, o["org"], "viewer")}, "viewer")
    assert viewer.get("/api/org/security/sending").status_code == 403
    worker_call("hard_compromise_watch")                      # nach Entsperren zählt nur neue Aktivität
    assert su.execute("SELECT count(*) AS n FROM ccm.send_blocks WHERE org_id = %s", (o["org"],)).fetchone()["n"] == 1

    # Betreiber: manuell sperren, Liste, Ereignisse, aufheben
    ad = op()
    r = ad.post("/api/admin/security/blocks", json={"org_id": o["org"], "user_id": str(o["user"]), "reason": "Meldung Missbrauch"})
    assert r.status_code == 201 and r.json()["reason"] == "operator", r.text
    blk = r.json()["block_id"]
    assert ad.post("/api/admin/security/blocks", json={"org_id": o["org"], "user_id": str(o["user"]), "reason": "Meldung Missbrauch"}
                   ).status_code == 409
    assert ad.post("/api/admin/security/blocks", json={"org_id": o["org"], "reason": "Meldung Missbrauch"}).status_code == 422
    assert ad.post("/api/admin/security/blocks", json={"org_id": o["org"], "user_id": str(uuid.uuid4()), "reason": "Meldung Missbrauch"}
                   ).status_code == 404
    r = ad.get("/api/admin/security/blocks", params={"org_id": o["org"]})
    assert r.status_code == 200 and [x["block_id"] for x in r.json()["items"]] == [blk]
    assert len(ad.get("/api/admin/security/blocks", params={"status": "all", "org_id": o["org"]}).json()["items"]) == 2
    r = ad.get("/api/admin/security/events", params={"org_id": o["org"], "limit": 2})
    assert r.status_code == 200 and len(r.json()["items"]) == 2 and r.json()["next_cursor"]
    r2 = ad.get("/api/admin/security/events", params={"org_id": o["org"], "cursor": r.json()["next_cursor"], "kind": "send_blocked"})
    assert r2.status_code == 200 and all(x["kind"] == "send_blocked" for x in r2.json()["items"])
    assert ad.get("/api/admin/security/events", params={"kind": "BAD KIND"}).status_code == 422
    r = ad.post(f"/api/admin/security/blocks/{blk}/release", json={"reason": "Geklärt mit Kunde"})
    assert r.status_code == 200 and r.json()["released_by"] == "operator"
    assert ad.post(f"/api/admin/security/blocks/{blk}/release", json={"reason": "Geklärt mit Kunde"}).status_code == 409
    assert ad.post(f"/api/admin/security/blocks/{uuid.uuid4()}/release", json={"reason": "Geklärt mit Kunde"}).status_code == 404


def test_send_spike_without_new_network_only_warns(su):
    o = new_org(su, "spk", mode="live")
    message(su, o, 300, status="delivered", queued_by=o["user"], ago="10 minutes")
    assert worker_call("hard_compromise_watch") >= 1
    assert su.execute("SELECT 1 FROM ccm.send_blocks WHERE org_id = %s", (o["org"],)).fetchone() is None
    assert su.execute("SELECT 1 FROM ccm.security_events WHERE org_id = %s AND kind = 'send_anomaly'", (o["org"],)).fetchone()


# =====================================================================================================
# 6  Benutzersicherheit: Anmeldehistorie, MFA-Nachweis, MFA-Pflicht über amr
# =====================================================================================================
def test_login_history_and_me_fields(su, api, orgs, monkeypatch):
    a, b = orgs
    su.execute("SELECT ccm.log(%s,%s,NULL,'login','user',%s,'{}'::jsonb,'198.51.100.0/24'::inet)", (a["org"], a["user"], str(a["user"])))
    c = api(a)
    r = c.get("/api/me/login-history")
    assert r.status_code == 200, r.text
    it = r.json()["items"][0]
    assert it["ip_prefix"] == "198.51.100.0/24" and it["org_id"] == a["org"] and it["device"] is None
    assert api(b).get("/api/me/login-history").json()["items"] == []          # nur eigene
    monkeypatch.setenv("CCM_IDENTITY_ACCOUNT_URL", "https://identity.test/ui/console/users/me")
    me = c.get("/api/me").json()
    assert me["session_mfa"] is False and me["identity_account_url"] == "https://identity.test/ui/console/users/me"
    su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (a["user"],))
    assert c.get("/api/me").json()["session_mfa"] is True


@pytest.mark.parametrize("amr,ok", [(["pwd"], False), (["pwd", "otp"], True), (["user", "hwk"], True)])
def test_require_mfa_flag(su, orgs, monkeypatch, amr, ok):
    from fastapi.testclient import TestClient
    from ccm import app as A
    from ccm import oidc
    a, _ = orgs
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (a["user"],)).fetchone()
    monkeypatch.setenv("CCM_OIDC_CLIENT_ID", "test-client")
    monkeypatch.setenv("CCM_REQUIRE_MFA", "1")
    monkeypatch.setattr(oidc, "authorize_url", lambda s, n, ch: f"https://identity.test/authorize?state={s}")
    monkeypatch.setattr(oidc, "exchange", lambda code, ver: {"id_token": "t"})
    monkeypatch.setattr(oidc, "verify_id_token", lambda t, n: {"iss": u["identity_issuer"], "sub": u["identity_subject"],
                                                              "email": f"u@{a['org']}.test", "email_verified": True, "amr": amr})
    cl = TestClient(A.app, base_url="https://testserver")
    state = cl.get("/auth/login", follow_redirects=False).headers["location"].split("state=")[1]
    r = cl.get(f"/auth/callback?code=c&state={state}", follow_redirects=False)
    assert r.status_code == 302
    if ok:
        assert r.headers["location"] == "/" and cl.cookies.get("__Host-ccm")
    else:
        assert r.headers["location"] == "/login?error=mfa_required" and not cl.cookies.get("__Host-ccm")
    cl.close()
    A.LIMIT.hits.clear()


def test_auth_callback_and_bad_webhook_rate_limited(monkeypatch):
    from fastapi.testclient import TestClient
    from ccm import app as A
    A.LIMIT.hits.clear()
    cl = unrecorded(TestClient(A.app, base_url="https://testserver"))
    try:
        codes = [cl.get("/auth/callback?code=x&state=y", follow_redirects=False).status_code for _ in range(31)]
        assert codes[0] == 302 and codes[-1] == 429
        monkeypatch.setenv("RESEND_WEBHOOK_SECRET", "whsec_" + "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=")
        hdr = {"svix-id": "msg_x", "svix-timestamp": "1", "svix-signature": "v1,AAAA", "content-type": "application/json"}
        codes = [cl.post("/hooks/resend", content=b"{}", headers=hdr).status_code for _ in range(61)]
        assert codes[0] == 401 and codes[-1] == 429
    finally:
        cl.close()
        A.LIMIT.hits.clear()


# =====================================================================================================
# 7  Anhangsrichtlinie block_risky auch beim Weiterleiten
# =====================================================================================================
def test_forward_respects_block_risky(su, api, orgs):
    a, _ = orgs
    su.execute("""INSERT INTO ccm.org_security(org_id, attachment_policy) VALUES (%s,'block_risky')
                  ON CONFLICT (org_id) DO UPDATE SET attachment_policy = 'block_risky'""", (a["org"],))
    csv_out = att(su, a, direction="out", filename="liste.csv", data=b"a,b\n1,2\n")
    pdf_out = att(su, a, direction="out")
    mid = sent_message(su, a, subject="Liste", atts=[csv_out, pdf_out])
    m = api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "message_id": str(mid)}).json()
    assert [str(x["attachment_id"]) for x in m["attachments"]] == [str(pdf_out)]
    assert [s["reason"] for s in m["skipped_attachments"]] == ["file_type_blocked_by_policy"]
    csv_in = att(su, a, filename="in.csv", data=b"x,y\n")
    _, iid = conversation(su, a, subject="Daten", atts=[csv_in])
    m = api(a).post("/api/mailbox/drafts", json={"reply_mode": "forward", "inbound_id": str(iid)}).json()
    assert m["attachments"] == [] and [s["reason"] for s in m["skipped_attachments"]] == ["file_type_blocked_by_policy"]


# =====================================================================================================
# 8  Rechtsvorgaben Marketing (docs/legal/MARKETING-PRUEFUNG.md)
# =====================================================================================================
def test_t1_no_open_pixel_in_aggregate_mode(monkeypatch):
    from ccm import tracking
    monkeypatch.setenv("CCM_TRACK_KEY", "track-key-" + "x" * 40)
    cid = uuid.uuid4()
    agg = tracking.Tracker(None, {"mode": "aggregate", "opens": True, "campaign_id": cid}, uuid.uuid4())
    per = tracking.Tracker(None, {"mode": "per_recipient", "opens": True, "campaign_id": cid}, uuid.uuid4())
    assert agg.pixel() == "" and "/o/" in per.pixel()


def test_t7_unsubscribe_key_rotation(monkeypatch):
    from ccm import unsub
    monkeypatch.setenv("CCM_UNSUB_KEY", "old-key-" + "a" * 40)
    old = unsub.token("org-x", "a@ext.test")
    monkeypatch.setenv("CCM_UNSUB_KEY", "new-key-" + "b" * 40)
    assert not unsub.verify("org-x", "a@ext.test", "marketing", old)
    monkeypatch.setenv("CCM_UNSUB_KEY_PREVIOUS", "old-key-" + "a" * 40)
    assert unsub.verify("org-x", "a@ext.test", "marketing", old)
    assert unsub.verify("org-x", "a@ext.test", "marketing", unsub.token("org-x", "a@ext.test"))
    assert not unsub.verify("org-x", "b@ext.test", "marketing", old) and not unsub.verify("org-x", "a@ext.test", "all", old)
    monkeypatch.setenv("CCM_UNSUB_KEY_PREVIOUS", "short")
    assert not unsub.verify("org-x", "a@ext.test", "marketing", old)


def test_marketing_rules_api(su, api, orgs):
    a, _ = orgs
    c = api(a)
    r = c.get("/api/org/marketing-rules")
    assert r.status_code == 200 and r.json()["subject_prefix"] is None and r.json()["frequency_limit"] is None
    su.execute("UPDATE ccm.orgs SET country = 'VN' WHERE org_id = %s", (a["org"],))
    d = c.get("/api/org/marketing-rules").json()
    assert (d["subject_prefix"], d["frequency_limit"], d["legal_phone_required"], d["legal_phone_set"]) == ("[QC]", 3, True, False)
    r = c.put("/api/org/marketing-rules", json={"subject_prefix_mode": "on", "subject_prefix": "[AD]", "frequency_limit": 0})
    assert r.status_code == 200 and r.json()["subject_prefix"] == "[AD]" and r.json()["frequency_limit"] is None, r.text
    r = c.put("/api/org/marketing-rules", json={"subject_prefix_mode": "always", "frequency_limit": 99, "x": 1})
    assert r.status_code == 422 and set(r.json()["details"]["fields"]) == {"subject_prefix_mode", "frequency_limit", "x"}
    viewer = api({"org": a["org"], "user": member(su, a["org"], "viewer")}, "viewer")
    assert viewer.get("/api/org/marketing-rules").status_code == 200
    assert viewer.put("/api/org/marketing-rules", json={}).status_code == 403
    r = c.patch("/api/org/settings", json={"legal_phone": "+84 28 1234 5678"})
    assert r.status_code == 200 and r.json()["legal_phone"] == "+84 28 1234 5678", r.text
    assert c.patch("/api/org/settings", json={"legal_phone": "call me"}).status_code == 422
    assert c.get("/api/org/marketing-rules").json()["legal_phone_set"] is True


def test_vn_campaign_prefix_footer_frequency_and_phone(su, api):
    from ccm import worker
    from .test_tracking import campaign, claim, mk, start, sub
    o = mk(su)
    org = o["org"]
    ca = api(o)
    sub(su, org, "lan@ext.test")
    su.execute("UPDATE ccm.orgs SET country = 'VN' WHERE org_id = %s", (org,))
    camp = campaign(ca)
    chk = ca.post(f"/api/campaigns/{camp['campaign_id']}/check").json()
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"confirm": {"version": chk["version"], "recipient_count": chk["recipient_count"]}})
    assert r.status_code == 422 and r.json()["error"] == "send_blocked", r.text            # T5: Telefon fehlt
    assert {"code": "legal_info_missing"} in r.json()["details"]["blockers"]
    su.execute("UPDATE ccm.orgs SET legal_phone = '+84 28 1234 5678', legal_email = 'info@netz.test' WHERE org_id = %s", (org,))
    camp = ca.get(f"/api/campaigns/{camp['campaign_id']}").json()
    start(ca, camp)
    job = claim(org)["lan@ext.test"]
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        pa = worker.build_payload(w.cursor(), job)[0]
    assert pa["subject"].startswith("[QC] ")                                             # T2
    html_ = pa["html"]
    assert "+84 28 1234 5678" in html_ and html_.index("+84 28 1234 5678") < html_.index(f"/u/{org}/marketing/")   # T5 vor Abmeldelink
    assert "info@netz.test" in pa["text"]
    # T4: Frequenzgrenze 1 je 24 h -> zweiter Werbeversand an dieselbe Person wird übersprungen
    su.execute("UPDATE ccm.send_jobs SET status = 'sent', sent_at = now() WHERE job_id = %s", (job["job_id"],))
    su.execute("INSERT INTO ccm.org_marketing_rules(org_id, frequency_limit) VALUES (%s, 1)", (org,))
    camp2 = campaign(ca)
    start(ca, camp2)
    job2 = claim(org)["lan@ext.test"]
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        with pytest.raises(LookupError, match="frequency_limit"):
            worker.build_payload(w.cursor(), job2)
