"""Strang Betrieb (ops, Migration 201): Betreiber-API für Systemzustand, Mailserver, Speicher, Postfachdiagnose, Sicherungen und
Wiederherstellungstests; Störungen/Wartungen als Erweiterung der Systemmeldungen; öffentliche Statusdaten.

Geprüft: Zugriff (Nicht-Betreiber 404, ohne MFA 403, Schreiben nur operator_admin mit Pflichtgrund, Protokoll), Berichtsfunktionen
nur für den Host (Superuser), keine erfundenen Werte ohne Mailserver (not_configured), Positivliste der öffentlichen Statusdaten
(keine Organisationen, internen Notizen, gezielten Meldungen), Zustandsableitung (Störung/Wartung/Worker), Cache und Ratenlimit.
Hostdaten werden hier als Bericht eingespielt (wie deploy/ops/ops-collect.sh); echte Messungen: docs/WIEDERHERSTELLUNG.md."""
from __future__ import annotations

import json
import secrets
import uuid

import psycopg
import pytest

from .conftest import connect, make_org
from .test_admin import REASON, opc  # noqa: F401  (Fixture)

MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from ccm import app as A
    for k in ("CCM_ADMIN_ALLOW_NO_MFA", "MAILCOW_API_URL", "MAILCOW_API_KEY", "CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER",
              "CCM_IMAP_MASTER_PASS"):
        monkeypatch.delenv(k, raising=False)
    A.LIMIT.hits.clear()
    yield
    A.LIMIT.hits.clear()


def host_report(su, **over):
    d = {"collected_at": 1, "services": [{"name": n, "state": "running", "health": "healthy" if n in ("api", "postgres") else None,
                                          "started_at": "2026-12-14T10:00:00Z", "restarts": 0}
                                         for n in ("api", "caddy", "clamav", "postgres", "web", "worker")],
         "disk": {"root": {"total_bytes": 150 * 10**9, "used_bytes": 24 * 10**9, "avail_bytes": 121 * 10**9, "used_pct": 16.0}},
         "load": {"1m": 0.2, "5m": 0.3, "15m": 0.3, "cpus": 4}, "memory": {"total_bytes": 8 * 10**9, "available_bytes": 5 * 10**9},
         "uptime_s": 3600, "cert": {"not_after": "2027-03-01T00:00:00Z", "days_left": 76},
         "version": {"commit": "abc123def456", "deployed_at": "2026-12-14T20:55:36Z", "contract": "2.3.0"},
         "database": {"size_bytes": 50 * MIB, "connections": 7, "migrations": 33, "last_migration": "201_ops.sql"},
         "backups": {"dir_bytes": 19 * MIB, "encrypted_bytes": 2 * MIB, "plain_files": 4},
         "mail_configured": False, "mailservers": []}
    d.update(over)
    su.execute("SELECT ccm.ops_host_report(%s::jsonb)", (json.dumps(d),))
    return d


def beat(su, age: str = "0 seconds"):
    su.execute("DELETE FROM ccm.worker_heartbeats")
    su.execute("INSERT INTO ccm.worker_heartbeats(worker, last_seen) VALUES ('ccm-worker-test', now() - %s::interval)", (age,))


def backup_report(su, **over):
    d = {"kind": "daily", "file": "ccm-daily-20261214T031700Z.dump", "size_bytes": 1314690, "sha256": "ab" * 32, "dump_entries": 2327,
         "dump_ok": True, "local": {"status": "ok", "encrypted": True, "snapshot": "b82bfdcc85b72e9e", "check": "ok"},
         "external": {"status": "not_configured", "kind": "none", "snapshot": None, "check": "skipped"},
         "started_at": "2026-12-14T03:17:00Z", "duration_s": 9, "dump_s": 1, "backup_dir_bytes": 2852694, "key_created": False,
         "ok": True, "retention": {"plain_days": 3, "within_days": 14, "daily": 14, "weekly": 8, "monthly": 12}}
    d.update(over)
    return su.execute("SELECT ccm.ops_backup_report(%s::jsonb) AS i", (json.dumps(d),)).fetchone()["i"]


def restore_report(su, **over):
    d = {"mode": "all", "source": "plain", "backup_file": "ccm-pre-deploy-20261214T205227Z.dump", "tested_at": "2026-12-14T22:18:11Z",
         "backup_taken_at": "2026-12-14T20:52:27Z", "backup_age_s": 5144, "backup_size_bytes": 1314690, "rto_s": 14.4,
         "steps_s": {"db_ready": 5.0, "restored": 7.6, "verified": 9.6, "db_rto": 9.6, "api_healthy": 13.8, "app_verified": 14.4},
         "checks": {"tables": 131, "audit_rows": 3, "audit_bad_hash": 0, "audit_bad_link": 0, "http_healthz": 200}, "ok": True,
         "error": None, "interval_last_s": 3638, "interval_median_s": 425, "interval_configured_s": 86400}
    d.update(over)
    return su.execute("SELECT ccm.ops_restore_report(%s::jsonb) AS i", (json.dumps(d),)).fetchone()["i"]


def last_op_log(su, action: str):
    return su.execute("SELECT details FROM ccm.audit WHERE action = %s ORDER BY id DESC LIMIT 1", (action,)).fetchone()


def mail_setup(su, o: dict) -> tuple[uuid.UUID, uuid.UUID]:
    dom = f"mx{uuid.uuid4().hex[:8]}.example.org"
    did = su.execute("""INSERT INTO ccm.mail_domains(org_id, domain, purpose, status, verify_token, verified_at, sync_state)
                        VALUES (%s,%s,'business','verified',%s, now(), 'pending_infrastructure') RETURNING domain_id""",
                     (o["org"], dom, secrets.token_hex(16))).fetchone()["domain_id"]
    su.execute("""INSERT INTO ccm.mail_domain_checks(org_id, domain_id, overall, results)
                  VALUES (%s,%s,'warning',%s::jsonb)""",
               (o["org"], did, json.dumps([{"key": "spf", "status": "ok"}, {"key": "dkim", "status": "missing"},
                                           {"key": "dmarc", "status": "warning"}, {"key": "mx", "status": "ok"}])))
    mid = su.execute("""INSERT INTO ccm.mailboxes(org_id, domain_id, local_part, address, kind, display_name, owner_user_id, quota_bytes,
                                                  used_bytes, usage_at, sync_state, last_error)
                        VALUES (%s,%s,'lan',%s,'personal','Lan',%s,%s,%s, now(),'error','mailcow_error')
                        RETURNING mailbox_id""",
                     (o["org"], did, f"lan@{dom}", o["user"], 100 * MIB, 25 * MIB)).fetchone()["mailbox_id"]
    return did, mid


READ_PATHS = ("/api/admin/ops/system", "/api/admin/ops/mailservers", "/api/admin/ops/storage", "/api/admin/ops/backups")


# ------------------------------------------------------------------ Zugriff
def test_access_non_operator_mfa_and_roles(su, orgs, api, opc):
    a, b = orgs
    tenant = api(a, "owner")
    for p in READ_PATHS + (f"/api/admin/ops/storage/orgs/{b['org']}", f"/api/admin/ops/mailboxes/{uuid.uuid4()}"):
        r = tenant.get(p)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, p
    assert tenant.post(f"/api/admin/notices/{uuid.uuid4()}/updates", json={"message": "x", "reason": REASON}).status_code == 404
    from fastapi.testclient import TestClient
    from ccm import app as A
    anon = TestClient(A.app, base_url="https://testserver")
    assert anon.get("/api/admin/ops/system").status_code == 404
    anon.close()
    nomfa, _ = opc("operator_admin", mfa=False)
    for p in READ_PATHS:
        r = nomfa.get(p)
        assert r.status_code == 403 and r.json()["error"] == "mfa_required", p
    ro, _ = opc("operator_readonly")
    assert ro.get("/api/admin/ops/system").status_code == 200
    r = ro.post(f"/api/admin/notices/{uuid.uuid4()}/updates", json={"message": "x", "reason": REASON})
    assert r.status_code == 403 and r.json()["error"] == "forbidden"


def test_report_functions_only_for_host(su):
    for role in ("ccm_app", "ccm_worker"):
        with connect(role) as c:
            for fn in ("ops_host_report", "ops_backup_report", "ops_restore_report"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(f"SELECT ccm.{fn}('{{}}'::jsonb)")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute("SELECT * FROM ccm.ops_backups")
    with pytest.raises(psycopg.errors.RaiseException):
        su.execute("SELECT ccm.ops_backup_report('{\"kind\": \"weekly\"}'::jsonb)")


# ------------------------------------------------------------------ Systemzustand
def test_system_state_from_host_report(su, opc):
    c, _ = opc("operator_readonly")
    su.execute("DELETE FROM ccm.ops_host_state")
    beat(su)
    r = c.get("/api/admin/ops/system").json()
    assert r["status"] == "unknown" and "host_report_missing" in r["problems"] and r["host"] is None
    assert r["database"]["schema_bytes"] > 0 and r["worker"]["age_s"] <= 5
    host_report(su)
    r = c.get("/api/admin/ops/system").json()
    assert r["status"] == "ok" and r["problems"] == []
    assert {s["name"] for s in r["host"]["services"]} >= {"api", "worker", "postgres", "caddy"}
    assert r["host"]["cert"]["days_left"] == 76 and r["host"]["version"]["commit"] == "abc123def456"
    assert r["database"]["migrations"] == 33 and r["database"]["server_version"] >= 17
    assert last_op_log(su, "admin.view.ops_system") is not None
    # Dienst aus, Platte voll, Zertifikat läuft ab, Worker steht
    svc = [{"name": "api", "state": "running", "health": "unhealthy", "started_at": "x", "restarts": 3},
           {"name": "worker", "state": "exited", "health": None, "started_at": "x", "restarts": 0}]
    host_report(su, services=svc, disk={"root": {"used_pct": 91.0}}, cert={"days_left": 5, "not_after": None})
    beat(su, "20 minutes")
    r = c.get("/api/admin/ops/system").json()
    assert r["status"] == "degraded"
    assert {"service_unhealthy:api", "service_down:worker", "disk_high", "cert_expiring", "worker_stale"} <= set(r["problems"])
    su.execute("UPDATE ccm.ops_host_state SET at = now() - interval '1 hour'")
    assert "host_report_stale" in c.get("/api/admin/ops/system").json()["problems"]
    host_report(su)
    beat(su)


def test_mailservers_not_configured_and_per_host(su, opc, monkeypatch):
    c, _ = opc("operator_support")
    host_report(su)
    r = c.get("/api/admin/ops/mailservers")
    assert r.status_code == 200
    assert r.json()["status"] == "not_configured" and r.json()["items"] == []        # keine erfundenen Werte
    ms = [{"label": "mailserver-1", "status": "ok", "reachable": True, "generated_at": 1, "age_s": 60, "overall": "ok",
           "findings": {"error": 0, "warn": 1}, "codes": [{"level": "warn", "code": "backup_offsite_missing"}],
           "version": None, "cert_days_left": 40.0, "load_1m": None, "disk_used_pct": None}]
    host_report(su, mail_configured=True, mailservers=ms)
    monkeypatch.setenv("MAILCOW_API_URL", "https://mx1.mail.test")
    monkeypatch.setenv("MAILCOW_API_KEY", "k")
    su.execute("SELECT ccm.ops_event('mailserver', 'queue_high', NULL, 'warn')")
    r = c.get("/api/admin/ops/mailservers").json()
    assert r["status"] == "ok" and r["items"][0]["cert_days_left"] == 40.0 and r["items"][0]["version"] is None
    assert any(e["code"] == "queue_high" for e in r["recent_events"])
    host_report(su, mail_configured=True, mailservers=[dict(ms[0], status="down", reachable=False)])
    assert c.get("/api/admin/ops/mailservers").json()["status"] == "down"
    host_report(su, mail_configured=True, mailservers=[])
    assert c.get("/api/admin/ops/mailservers").json()["status"] == "unknown"
    host_report(su)


# ------------------------------------------------------------------ Speicher, Postfachdiagnose
def test_storage_per_org_and_mailbox(su, orgs, opc):
    a, b = orgs
    host_report(su)
    _, mid = mail_setup(su, a)
    su.execute("""INSERT INTO ccm.attachments(org_id, direction, filename, content_type, size, sha256, data)
                  VALUES (%s,'out','a.pdf','application/pdf',3,'\\x00','\\x010203')""", (a["org"],))
    adm, _ = opc("operator_admin")
    r = adm.get("/api/admin/ops/storage")
    assert r.status_code == 200
    j = r.json()
    assert j["database"]["schema_bytes"] > 0 and j["backups"]["encrypted_bytes"] == 2 * MIB and j["next_cursor"] is None
    row = next(x for x in j["items"] if x["org_id"] == a["org"])
    assert (row["attachments_bytes"], row["mailboxes"], row["mailbox_quota_bytes"], row["mailbox_used_bytes"]) == (3, 1, 100 * MIB, 25 * MIB)
    assert next(x for x in j["items"] if x["org_id"] == b["org"])["mailboxes"] == 0
    d = adm.get(f"/api/admin/ops/storage/orgs/{a['org']}").json()
    mb = d["mailbox_items"][0]
    assert mb["mailbox_id"] == str(mid) and mb["address"].startswith("lan@") and mb["used_ratio"] == 0.25
    ro, _ = opc("operator_readonly")
    assert ro.get(f"/api/admin/ops/storage/orgs/{a['org']}").json()["mailbox_items"][0]["address"] is None
    assert adm.get("/api/admin/ops/storage/orgs/nope-unknown").status_code == 404
    assert adm.get("/api/admin/ops/storage/orgs/BAD!").status_code == 404
    assert last_op_log(su, "admin.view.ops_org_storage")["details"]["org"] == a["org"]


def test_mailbox_diagnosis(su, orgs, opc):
    a, _ = orgs
    _, mid = mail_setup(su, a)
    adm, _ = opc("operator_admin")
    r = adm.get(f"/api/admin/ops/mailboxes/{mid}")
    assert r.status_code == 200
    j = r.json()
    assert j["sync"]["state"] == "error" and j["sync"]["last_error"] == "mailcow_error"
    assert j["quota"]["used_ratio"] == 0.25 and j["domain_state"]["sync_state"] == "pending_infrastructure"
    assert j["delivery_failures"]["source"] == "platform_sending" and j["delivery_failures"]["items"] == []
    assert j["mailserver"] in ("not_configured", "unknown", "ok", "degraded", "down")
    assert adm.get(f"/api/admin/ops/mailboxes/{uuid.uuid4()}").status_code == 404
    assert adm.get("/api/admin/ops/mailboxes/kein-uuid").status_code == 404
    # Nur der Code, nie der Text
    code = lambda t: su.execute("SELECT ccm.ops_smtp_code(%s) AS c", (t,)).fetchone()["c"]
    assert code("550 5.1.1 <x@y.test>: Recipient address rejected") == "5.1.1"
    assert code("421 try again later") == "421" and code("mailbox full") is None


# ------------------------------------------------------------------ Sicherungen, Wiederherstellungstests
def test_backups_and_restore_tests(su, opc):
    c, _ = opc("operator_readonly")
    su.execute("DELETE FROM ccm.ops_backups")
    su.execute("DELETE FROM ccm.ops_restore_tests")
    host_report(su)
    r = c.get("/api/admin/ops/backups").json()
    assert r["status"] == "error" and {"no_successful_backup", "no_restore_test"} <= set(r["problems"])
    assert r["last_success"] is None and r["restore_test"] is None
    backup_report(su)
    restore_report(su)
    r = c.get("/api/admin/ops/backups").json()
    assert r["status"] == "warning" and r["problems"] == ["external_not_configured"]
    ext = next(t for t in r["targets"] if t["type"] == "external")
    assert ext == {"type": "external", "kind": "none", "configured": False, "encrypted": True, "status": "not_configured",
                   "last_success_at": None}
    assert r["last_success"]["duration_s"] == 9 and r["restore_test"]["rto_s"] == 14.4 and r["restore_test"]["db_rto_s"] == 9.6
    assert r["restore_test"]["rpo_s"] == 86400 and r["last_app_restore"]["rto_s"] == 14.4
    assert r["items"][0]["local"]["encrypted"] is True and r["schedule"]["interval_s"] == 86400
    backup_report(su, external={"status": "ok", "kind": "s3", "snapshot": "x", "check": "ok"})
    r = c.get("/api/admin/ops/backups?limit=1").json()
    assert r["status"] == "ok" and len(r["items"]) == 1
    assert next(t for t in r["targets"] if t["type"] == "external")["kind"] == "s3"
    assert "host" not in json.dumps(r["targets"])                                        # nur Art, keine Hostnamen
    restore_report(su, ok=False, error="audit_chain_broken")
    r = c.get("/api/admin/ops/backups").json()
    assert r["status"] == "error" and "restore_test_failed" in r["problems"] and r["restore_test"]["error"] == "audit_chain_broken"
    backup_report(su, ok=False, local={"status": "fail"})
    assert "last_backup_failed" in c.get("/api/admin/ops/backups").json()["problems"]


# ------------------------------------------------------------------ Störungen und Wartungen (Systemmeldungen erweitert)
def test_incident_lifecycle_and_updates(su, orgs, api, opc):
    a, _ = orgs
    adm, _ = opc("operator_admin")
    r = adm.post("/api/admin/notices", json={"title": "Versand verzögert", "body": "Mails werden verzögert zugestellt.",
                                             "severity": "warning", "kind": "incident", "components": ["sending"], "public": True,
                                             "internal_notes": "Resend 5xx seit 10:02", "update_message": "Wir untersuchen."})
    assert r.status_code == 201, r.text
    n = r.json()
    assert (n["kind"], n["status"], n["components"], n["public"]) == ("incident", "investigating", ["sending"], True)
    assert n["updates"][0]["public_message"] == "Wir untersuchen."
    nid = n["notice_id"]
    # Mandanten sehen die Meldung (bestehende Schnittstelle), ohne interne Notiz
    seen = [x for x in api(a, "viewer").get("/api/notices").json()["items"] if x["id"] == nid]
    assert seen and "internal_notes" not in seen[0]
    # Fortschritt: Pflichtgrund, Status prüfen
    p = f"/api/admin/notices/{nid}/updates"
    assert adm.post(p, json={"status": "identified", "message": "Ursache gefunden"}).json()["details"]["fields"]["reason"] == "required"
    assert adm.post(p, json={"status": "completed", "reason": REASON}).status_code == 422             # Wartungsstatus
    assert adm.post(p, json={"status": "bogus", "reason": REASON}).status_code == 422
    assert adm.post(p, json={"reason": REASON}).status_code == 422                                     # nichts zu melden
    assert adm.post(p, json={"message": "x", "reason": REASON, "evil": 1}).status_code == 422
    r = adm.post(p, json={"status": "identified", "message": "Ursache beim Anbieter erkannt", "internal_note": "Ticket 99",
                          "reason": REASON})
    assert r.status_code == 201 and r.json()["status"] == "identified" and len(r.json()["updates"]) == 2
    assert last_op_log(su, "admin.notice.progress")["details"]["reason"] == REASON
    r = adm.post(p, json={"status": "resolved", "message": "Behoben.", "reason": REASON}).json()
    assert r["status"] == "resolved" and r["resolved_at"] and r["active"] is False
    assert nid not in [x["id"] for x in api(a, "viewer").get("/api/notices").json()["items"]]
    lst = adm.get("/api/admin/notices").json()["items"]
    assert next(x for x in lst if x["notice_id"] == nid)["updates"][-1]["status"] == "resolved"
    assert adm.post(f"/api/admin/notices/{uuid.uuid4()}/updates", json={"message": "x", "reason": REASON}).status_code == 404
    plain = adm.post("/api/admin/notices", json={"title": "Hinweis", "severity": "info"}).json()
    assert plain["kind"] == "notice" and plain["status"] is None
    assert adm.post(f"/api/admin/notices/{plain['notice_id']}/updates", json={"message": "x", "reason": REASON}).status_code == 422


def test_notice_validation(su, orgs, opc):
    a, _ = orgs
    adm, _ = opc("operator_admin")
    post = lambda **d: adm.post("/api/admin/notices", json={"title": "T", "severity": "info", **d})
    assert post(kind="outage").status_code == 422
    assert post(kind="incident", status="scheduled").status_code == 422
    assert post(kind="incident", components=["database"]).status_code == 422
    assert post(kind="incident", public=True, org_ids=[a["org"]]).json()["details"]["fields"]["public"] == "targeted_notice"
    assert post(kind="incident", window_starts_at="2027-01-01T00:00:00Z").status_code == 422
    assert post(kind="maintenance", window_starts_at="2027-01-01T02:00:00Z", window_ends_at="2027-01-01T01:00:00Z").status_code == 422
    assert post(kind="notice", status="investigating").status_code == 422
    assert post(security_incident_id="nope").status_code == 422
    m = post(kind="maintenance", window_starts_at="2027-01-10T02:00:00Z", window_ends_at="2027-01-10T03:00:00Z",
             components=["webmail", "mailboxes"], security_incident_id=str(uuid.uuid4())).json()
    assert m["status"] == "scheduled" and m["components"] == ["mailboxes", "webmail"]
    r = adm.put(f"/api/admin/notices/{m['notice_id']}", json={"kind": "incident"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["kind"] == "immutable"
    r = adm.put(f"/api/admin/notices/{m['notice_id']}", json={"status": "in_progress", "public": True, "update_message": "Beginnt"})
    assert r.status_code == 200 and r.json()["status"] == "in_progress" and r.json()["updates"][-1]["public_message"] == "Beginnt"
    r = adm.put(f"/api/admin/notices/{m['notice_id']}", json={"status": "completed"}).json()
    assert r["resolved_at"] and r["active"] is False


# ------------------------------------------------------------------ Domainübersicht mit DNS-Prüfstand
def test_domain_overview_dns(su, orgs, opc):
    a, _ = orgs
    did, _ = mail_setup(su, a)
    su.execute("""INSERT INTO ccm.domain_checks(org_id, sender_id, domain, spf, dkim, dmarc, source, checked_by)
                  SELECT org_id, sender_id, domain, 'pass','pass','missing','manual','test' FROM ccm.sender_identities
                   WHERE sender_id = %s""", (a["sender"],))
    c, _ = opc("operator_readonly")
    items = c.get("/api/admin/domains/overview").json()["items"]
    mail = next(x for x in items if x["id"] == str(did))
    assert mail["dns"] | {"checked_at": None} == {"spf": "ok", "dkim": "missing", "dmarc": "warning", "mx": "ok", "checked_at": None,
                                                 "source": "dnscheck"}
    snd = next(x for x in items if x["id"] == str(a["sender"]))
    assert (snd["dns"]["spf"], snd["dns"]["dmarc"], snd["dns"]["mx"]) == ("pass", "missing", None)


# ------------------------------------------------------------------ Öffentliche Statusdaten
def test_public_status_minimal_and_derived(su, api, opc, monkeypatch):
    from fastapi.testclient import TestClient
    from ccm import app as A
    su.execute("UPDATE ccm.system_notices SET public = false")
    host_report(su)
    beat(su)
    anon = TestClient(A.app, base_url="https://testserver")
    r = anon.get("/api/public/status")
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=30"
    j = r.json()
    assert set(j) == {"schema", "generated_at", "status", "components", "incidents", "maintenance"}
    assert set(j["components"]) == {"sending", "mailboxes", "webmail", "api"}
    assert j["components"] == {"api": "operational", "sending": "operational", "mailboxes": "not_available", "webmail": "not_available"}
    assert j["status"] == "operational"
    # Störung (öffentlich) und gezielte/interne Meldungen
    o = make_org(su, f"pub-{uuid.uuid4().hex[:6]}")
    adm, _ = opc("operator_admin")
    adm.post("/api/admin/notices", json={"title": "Nur intern", "severity": "critical", "kind": "incident", "components": ["api"],
                                         "internal_notes": "GEHEIM-NOTIZ"})
    adm.post("/api/admin/notices", json={"title": "Gezielt", "severity": "critical", "org_ids": [o["org"]]})
    inc = adm.post("/api/admin/notices", json={"title": "Versand gestört", "body": "Wir arbeiten daran.", "severity": "critical",
                                               "kind": "incident", "components": ["sending"], "public": True,
                                               "internal_notes": "GEHEIM-NOTIZ", "update_message": "Untersuchung läuft"}).json()
    adm.post("/api/admin/notices", json={"title": "Wartung Webmail", "severity": "info", "kind": "maintenance", "public": True,
                                         "components": ["api"], "window_starts_at": "2020-01-01T00:00:00Z",
                                         "window_ends_at": "2099-01-01T00:00:00Z"})
    body = anon.get("/api/public/status").text
    j = json.loads(body)
    for secret in ("GEHEIM-NOTIZ", "Nur intern", "Gezielt", o["org"], "abc123def456", "internal_notes", "operator"):
        assert secret not in body
    assert j["components"]["sending"] == "major_outage" and j["components"]["api"] == "maintenance" and j["status"] == "major_outage"
    assert [i["title"] for i in j["incidents"]] == ["Versand gestört"] and j["incidents"][0]["updates"][0]["message"] == "Untersuchung läuft"
    assert j["maintenance"][0]["title"] == "Wartung Webmail"
    adm.post(f"/api/admin/notices/{inc['notice_id']}/updates", json={"status": "monitoring", "reason": REASON})
    assert anon.get("/api/public/status").json()["components"]["sending"] == "degraded"
    su.execute("UPDATE ccm.system_notices SET public = false")
    # Worker steht → Versand gestört (automatisch erkannt); Mailserver konfiguriert und erreichbar → Postfächer/Webmail betriebsbereit
    beat(su, "30 minutes")
    monkeypatch.setenv("MAILCOW_API_URL", "https://mx1.mail.test")
    monkeypatch.setenv("MAILCOW_API_KEY", "k")
    for k in ("CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER", "CCM_IMAP_MASTER_PASS"):
        monkeypatch.setenv(k, "x")
    host_report(su, mail_configured=True, mailservers=[{"label": "mailserver-1", "status": "ok"}])
    j = anon.get("/api/public/status").json()
    assert j["components"] == {"api": "operational", "sending": "major_outage", "mailboxes": "operational", "webmail": "operational"}
    beat(su)
    host_report(su)
    # Ratenlimit je IP
    A.LIMIT.hits.clear()
    codes = [anon.get("/api/public/status").status_code for _ in range(62)]
    assert codes.count(429) >= 1 and anon.get("/api/public/status").json()["error"] == "rate_limited"
    anon.close()


def test_public_status_sending_not_available_without_verified_sender(su, orgs):
    """Ohne verifizierte Standard-Absenderdomain wird Versand öffentlich nicht als betriebsbereit gemeldet."""
    from fastapi.testclient import TestClient
    from ccm import app as A
    su.execute("UPDATE ccm.system_notices SET public = false")
    host_report(su)
    beat(su)
    ids = [r["sender_id"] for r in su.execute(
        "UPDATE ccm.sender_identities SET domain_status = 'pending' WHERE domain_status = 'verified' AND is_default "
        "RETURNING sender_id").fetchall()]
    try:
        anon = TestClient(A.app, base_url="https://testserver")
        j = anon.get("/api/public/status").json()
        assert j["components"]["sending"] == "not_available"
        assert j["components"]["api"] == "operational"
    finally:
        if ids:
            su.execute("UPDATE ccm.sender_identities SET domain_status = 'verified' WHERE sender_id = ANY(%s)", (ids,))
