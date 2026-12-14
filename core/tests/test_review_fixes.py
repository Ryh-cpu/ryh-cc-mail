"""Korrekturen aus der Sicherheitsprüfung (Migration 050). Je Befund mindestens ein Test. Resend wird nie aufgerufen
(nur Datenbankfunktionen und Payload-Aufbau; wo gesendet würde, ist resend.send ersetzt)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from .conftest import add_test_recipient, connect, contact, make_org

os.environ.setdefault("CCM_UNSUB_KEY", "test-unsub-key-" + "u" * 40)
os.environ.setdefault("CCM_SECRET_KEY", base64.b64encode(b"k" * 32).decode())


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Nach jedem Test alle Mandanten sperren, damit spätere claim_jobs-/claim_system_mails-Aufrufe nichts davon vergeben."""
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


# ------------------------------------------------------------------ Hilfen
def mk(su, mode: str = "live", marketing: bool = True) -> dict:
    o = make_org(su, f"r-{uuid.uuid4().hex[:10]}", mode=mode)
    su.execute("UPDATE ccm.orgs SET marketing_enabled = %s, legal_name = 'Netzwerk e.V.', legal_address = 'Hauptstr. 1' WHERE org_id = %s",
               (marketing, o["org"]))
    return o


def seal_sender(su, o: dict):
    from ccm.security import seal
    su.execute("UPDATE ccm.sender_identities SET api_key_enc = %s WHERE sender_id = %s", (seal("re_test_key", str(o["sender"])), o["sender"]))


def consent(su, org: str, cid, status: str = "granted", method: str = "double_opt_in", at=None):
    su.execute("INSERT INTO ccm.consents(org_id, contact_id, purpose, status, method, at) VALUES (%s,%s,'marketing',%s,%s,%s)",
               (org, cid, status, method, at or datetime.now(timezone.utc)))


def subscriber(su, org: str, email: str) -> uuid.UUID:
    cid = contact(su, org, email, tags=["news"])
    consent(su, org, cid)
    return cid


def campaign(c, **kw) -> dict:
    body = {"name": "News", "subject": "News", "body_html": "<p>Hallo</p>", "audience": {"tags": ["news"]}}
    body.update(kw)
    r = c.post("/api/campaigns", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def send_campaign(c, camp: dict):
    n = c.post(f"/api/campaigns/{camp['campaign_id']}/check").json()["recipient_count"]
    r = c.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
               json={"confirm": {"version": camp["version"], "recipient_count": n}})
    assert r.status_code == 202, r.text


def claim(org: str) -> list[dict]:
    with connect("ccm_worker") as w:
        return [j for j in w.execute("SELECT * FROM ccm.claim_jobs(100, '1 minute')").fetchall() if j["org_id"] == org]


def as_app(org: str):
    c = connect("ccm_app")
    c.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
    return c


def worker_build(org: str, job: dict):
    from ccm import worker
    with connect("ccm_worker") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (org,))
        return worker.build_payload(w.cursor(), job)


def scheduled_individual(su, o: dict, cid) -> uuid.UUID:
    """Reguläre Einzelnachricht an einen Kontakt, geplant in einer Stunde (wie POST /api/messages/{id}/schedule)."""
    m = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                               recipient_contact_ids) VALUES (%s,%s,'individual','regular',true,'S','<p>x</p>',%s)
                      RETURNING message_id, version""", (o["org"], o["user"], [cid])).fetchone()
    with as_app(o["org"]) as c:
        c.execute("SELECT ccm.enqueue_message_at(%s,%s,%s,%s,%s,1,'regular','fp',NULL, now() + interval '1 hour')",
                  (o["org"], o["user"], m["message_id"], uuid.uuid4(), m["version"]))
    return m["message_id"]


def ledger(su, job) -> set:
    return {r["kind"] for r in su.execute("SELECT kind FROM ccm.usage_ledger WHERE job_id = %s", (job,)).fetchall()}


# ------------------------------------------------------------------ 1  Einwilligung gehört zur Adresse
def test_address_change_withdraws_consent_and_blocks_doi(api, su):
    o = mk(su, mode="internal_only")
    org = o["org"]
    ca = api(o)
    cid = subscriber(su, org, "alt@x.test")
    mail = uuid.uuid4()
    th = hashlib.sha256(b"tok-" + mail.bytes).digest()
    su.execute("""INSERT INTO ccm.consent_tokens(token_hash, org_id, contact_id, mail_id, text_version) VALUES (%s,%s,%s,%s,'v1')""",
               (th, org, cid, mail))
    su.execute("""INSERT INTO ccm.system_mails(mail_id, org_id, to_email, kind, payload) VALUES (%s,%s,'alt@x.test','doi_confirm',%s)""",
               (mail, org, json.dumps({"contact_id": str(cid)})))
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (%s,'email_reserved',1,%s)", (org, mail))
    r = ca.patch(f"/api/contacts/{cid}", json={"email": "neu@x.test"})
    assert r.status_code == 200, r.text
    v = ca.get(f"/api/contacts/{cid}/consents").json()
    assert v["current"]["status"] == "withdrawn" and v["current"]["method"] == "address_changed" and v["marketing_allowed"] is False
    assert su.execute("SELECT expires_at <= now() AS x FROM ccm.consent_tokens WHERE token_hash = %s", (th,)).fetchone()["x"]
    sm = su.execute("SELECT status, last_error FROM ccm.system_mails WHERE mail_id = %s", (mail,)).fetchone()
    assert (sm["status"], sm["last_error"]) == ("blocked", "address_changed")
    assert ledger(su, mail) == {"email_reserved", "email_released"}
    # gleiche Adresse anders geschrieben (gleiches email_norm): kein Widerruf
    consent(su, org, cid)
    assert ca.patch(f"/api/contacts/{cid}", json={"email": "NEU@x.test"}).status_code == 200
    assert ca.get(f"/api/contacts/{cid}/consents").json()["current"]["status"] == "granted"
    det = [r["d"] for r in su.execute("SELECT details::text AS d FROM ccm.audit WHERE org_id = %s AND action = 'contact.address_changed'",
                                      (org,)).fetchall()]
    assert len(det) == 1 and "@" not in det[0]


def test_campaign_job_fails_when_recipient_changed(api, su):
    o = mk(su)
    org = o["org"]
    seal_sender(su, o)
    ca = api(o)
    cid = subscriber(su, org, "vorher@x.test")
    camp = campaign(ca)
    send_campaign(ca, camp)
    jobs = claim(org)
    assert len(jobs) == 1 and jobs[0]["recipient_norm"] == "vorher@x.test"
    # Adresse nach dem Einreihen geändert; Einwilligung für die neue Adresse erneut erteilt (sonst schon consent_withdrawn)
    su.execute("UPDATE ccm.contacts SET email = 'nachher@x.test', email_norm = 'nachher@x.test' WHERE contact_id = %s", (cid,))
    consent(su, org, cid)
    with pytest.raises(LookupError, match="recipient_changed"):
        worker_build(org, jobs[0])


# ------------------------------------------------------------------ 2  Endgültiges Löschen gesendeter Nachrichten
def sent_message(su, o: dict, email: str = "x@ext.test", sent_ago: str = "1 hour") -> tuple[uuid.UUID, str]:
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, state, subject, body_html, to_addrs, sender_id)
                        VALUES (%s,%s,'conversation','regular','sent','Geheim','<p>Inhalt</p>',%s,%s) RETURNING message_id""",
                     (o["org"], o["user"], json.dumps([{"email": email}]), o["sender"])).fetchone()["message_id"]
    pid = "re_" + uuid.uuid4().hex
    jid = su.execute(f"""INSERT INTO ccm.send_jobs(org_id, message_id, kind, status, provider_email_id, first_attempt_at, sent_at)
                         VALUES (%s,%s,'conversation','sent',%s, now() - interval '{sent_ago}', now() - interval '{sent_ago}')
                         RETURNING job_id""", (o["org"], mid, pid)).fetchone()["job_id"]
    su.execute("""INSERT INTO ccm.message_recipients(org_id, message_id, job_id, email, email_norm, role, status)
                  VALUES (%s,%s,%s,%s,%s,'to','delivered')""", (o["org"], mid, jid, email, email))
    su.execute("INSERT INTO ccm.delivery_events(event_id, org_id, provider_email_id, type, recipients) VALUES (%s,%s,%s,'email.delivered',%s)",
               ("ev_" + uuid.uuid4().hex, o["org"], pid, [email]))
    return mid, pid


def test_delete_sent_message_too_recent_then_tombstone(api, orgs, su, monkeypatch):
    a, _ = orgs
    ca = api(a)
    mid, pid = sent_message(su, a)
    assert ca.post(f"/api/mailbox/messages/{mid}/trash").status_code == 200
    r = ca.delete(f"/api/mailbox/messages/{mid}")
    assert r.status_code == 409 and r.json()["error"] == "too_recent"
    r = ca.post("/api/mailbox/trash/empty").json()
    assert r["too_recent"] == 1 and r["deleted"] == 0 and r["remaining"] == 0
    # automatisches Leeren nach 30 Tagen überspringt sie ebenfalls
    su.execute("UPDATE ccm.messages SET trashed_at = now() - interval '31 days' WHERE message_id = %s", (mid,))
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.mailbox_purge_due(500)")
    assert su.execute("SELECT mailbox_folder FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()["mailbox_folder"] == "trash"

    # nach 7 Tagen: Hülle statt Löschen
    su.execute("UPDATE ccm.send_jobs SET sent_at = now() - interval '8 days', first_attempt_at = now() - interval '8 days' "
               "WHERE message_id = %s", (mid,))
    assert ca.delete(f"/api/mailbox/messages/{mid}").status_code == 204
    m = su.execute("SELECT subject, body_html, to_addrs, mailbox_folder, trashed_at FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()
    assert (m["subject"], m["body_html"], m["to_addrs"], m["mailbox_folder"], m["trashed_at"]) == ("", "", [], "deleted", None)
    j = su.execute("SELECT status, provider_email_id, sent_at FROM ccm.send_jobs WHERE message_id = %s", (mid,)).fetchone()
    assert j["status"] == "sent" and j["provider_email_id"] == pid and j["sent_at"]
    mr = su.execute("SELECT email, email_norm, email_hash FROM ccm.message_recipients WHERE message_id = %s", (mid,)).fetchone()
    assert mr["email"] == "deleted@invalid" and mr["email_norm"].endswith("@invalid") and mr["email_hash"]
    ev = su.execute("SELECT recipients FROM ccm.delivery_events WHERE provider_email_id = %s", (pid,)).fetchone()
    assert ev["recipients"] == ["deleted@invalid"]
    for url in (f"/api/messages/{mid}", f"/api/mailbox/messages?folder=sent", f"/api/mailbox/search?q=Geheim"):
        r = ca.get(url)
        assert r.status_code in (200, 404) and str(mid) not in r.text
    assert ca.post(f"/api/mailbox/messages/{mid}/restore").status_code == 404

    # späte Beschwerde zur gelöschten Mail: Sperre über den gesicherten Hash, Notbremse zählt weiter
    su.execute("SELECT ccm.ingest_event(%s,'email.complained',%s,now(),%s,NULL,NULL)", ("ev_" + uuid.uuid4().hex, pid, ["x@ext.test"]))
    s = su.execute("SELECT reason FROM ccm.suppressions WHERE org_id = %s AND email_hash = ccm.email_hash(%s,'x@ext.test')",
                   (a["org"], a["org"])).fetchone()
    assert s and s["reason"] == "complaint"
    assert su.execute("SELECT status FROM ccm.message_recipients WHERE message_id = %s", (mid,)).fetchone()["status"] == "complained"


# ------------------------------------------------------------------ 3  Systemmails: Limits und Webhook
def test_system_mails_respect_caps_and_feed_suppressions(su):
    o = mk(su, mode="internal_only")
    org = o["org"]
    su.execute("UPDATE ccm.org_limits SET contract_daily_cap = 2 WHERE org_id = %s", (org,))
    cid = contact(su, org, "doi@x.test")
    mails = []
    for _ in range(3):
        mails.append(su.execute("""INSERT INTO ccm.system_mails(org_id, to_email, kind, payload) VALUES (%s,'doi@x.test','doi_confirm',%s)
                                   RETURNING mail_id""", (org, json.dumps({"contact_id": str(cid)}))).fetchone()["mail_id"])
    # eine Mail heute schon verbraucht -> nur noch eine Systemmail vergebbar
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (%s,'email_reserved',1,%s)", (org, uuid.uuid4()))
    with connect("ccm_worker") as w:
        got = [r for r in w.execute("SELECT * FROM ccm.claim_system_mails(100, '1 minute')").fetchall() if r["org_id"] == org]
        assert len(got) == 1
        assert ledger(su, got[0]["mail_id"]) == {"email_reserved"}
        lim = su.execute("SELECT used_today FROM ccm.effective_limits(%s)", (org,)).fetchone()
        assert lim["used_today"] == 2
        # Fehlschlag gibt die Reservierung frei; danach ist wieder eine vergebbar
        w.execute("SELECT ccm.system_mail_result(%s,'failed',NULL,'x',NULL)", (got[0]["mail_id"],))
        assert ledger(su, got[0]["mail_id"]) == {"email_reserved", "email_released"}
        got2 = [r for r in w.execute("SELECT * FROM ccm.claim_system_mails(100, '1 minute')").fetchall() if r["org_id"] == org]
        assert len(got2) == 1
        w.execute("SELECT ccm.system_mail_result(%s,'sent','re_sys_1',NULL,NULL)", (got2[0]["mail_id"],))
        assert ledger(su, got2[0]["mail_id"]) == {"email_reserved", "email_sent"}
        assert [r for r in w.execute("SELECT * FROM ccm.claim_system_mails(100, '1 minute')").fetchall() if r["org_id"] == org] == []

    # Stundenlimit (Stufe 1: 40/h) zählt Versandjobs und Systemmails
    su.execute("UPDATE ccm.org_limits SET contract_daily_cap = NULL WHERE org_id = %s", (org,))
    mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, state, sender_id)
                        VALUES (%s,%s,'individual','regular',true,'sent',%s) RETURNING message_id""", (org, o["user"], o["sender"])).fetchone()["message_id"]
    for i in range(39):
        su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, recipient_norm, status, sent_at)
                      VALUES (%s,%s,'individual',%s,'sent',now())""", (org, mid, f"h{i}@x.test"))
    with connect("ccm_worker") as w:     # 39 Jobs + 1 Systemmail in dieser Stunde = 40
        assert [r for r in w.execute("SELECT * FROM ccm.claim_system_mails(100, '1 minute')").fetchall() if r["org_id"] == org] == []

    # Webhook zur Systemmail: Beschwerde sperrt die Adresse
    assert su.execute("SELECT ccm.ingest_event(%s,'email.complained','re_sys_1',now(),%s,NULL,NULL) AS r",
                      ("ev_" + uuid.uuid4().hex, ["doi@x.test"])).fetchone()["r"] is True
    assert su.execute("SELECT reason FROM ccm.suppressions WHERE org_id = %s AND email_hash = ccm.email_hash(%s,'doi@x.test')",
                      (org, org)).fetchone()["reason"] == "complaint"
    assert su.execute("SELECT delivery_status FROM ccm.system_mails WHERE mail_id = %s",
                      (got2[0]["mail_id"],)).fetchone()["delivery_status"] == "complained"
    assert su.execute("SELECT org_id FROM ccm.delivery_events WHERE provider_email_id = 're_sys_1'").fetchone()["org_id"] == org


# ------------------------------------------------------------------ 4  Abmeldung nur per Double-Opt-in umkehrbar
def test_unsubscribe_only_reversible_by_double_opt_in(api, su):
    o = mk(su, mode="internal_only")
    org = o["org"]
    ca = api(o)
    cid = subscriber(su, org, "ab@x.test")
    add_test_recipient(su, org, "ab@x.test")
    # Abmeldung über den Link (wie ccm.unsubscribe_apply)
    consent(su, org, cid, "withdrawn", "unsubscribe")
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event) "
               "VALUES (%s, ccm.email_hash(%s,'ab@x.test'), 'unsubscribed', 'marketing', 'unsubscribe_link')", (org, org))
    rm = {"email": "ab@x.test", "scope": "marketing", "confirm": True}
    r = ca.post("/api/suppressions/remove", json=rm)
    assert r.status_code == 409 and r.json()["error"] == "requires_double_opt_in"
    with as_app(org) as c:                                        # auch direkt an der API vorbei nicht
        assert c.execute("DELETE FROM ccm.suppressions WHERE reason = 'unsubscribed'").rowcount == 0
    body = {"method": "form", "text_version": "v1", "note": "Formular unterschrieben"}
    r = ca.post(f"/api/contacts/{cid}/consents", json=body)
    assert r.status_code == 409 and r.json()["error"] == "requires_double_opt_in"
    with pytest.raises(psycopg.Error, match="requires_double_opt_in"):
        su.execute("DELETE FROM ccm.suppressions WHERE org_id = %s", (org,))
        consent(su, org, cid, "granted", "imported_evidence")
    # Double-Opt-in ist erlaubt (Abmeldesperre blockiert die Bestätigungsanfrage nicht) und hebt die Sperre auf
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, source_event) "
               "VALUES (%s, ccm.email_hash(%s,'ab@x.test'), 'unsubscribed', 'marketing', 'unsubscribe_link') ON CONFLICT DO NOTHING", (org, org))
    r = ca.post(f"/api/contacts/{cid}/consents/double-opt-in", json={"text_version": "nl-v2"})
    assert r.status_code == 202, r.text
    th = su.execute("SELECT token_hash FROM ccm.consent_tokens WHERE contact_id = %s", (cid,)).fetchone()["token_hash"]
    assert su.execute("SELECT ccm.doi_confirm(%s,%s,NULL) AS r", (org, th)).fetchone()["r"] == "confirmed"
    assert su.execute("SELECT count(*) AS n FROM ccm.suppressions WHERE org_id = %s", (org,)).fetchone()["n"] == 0
    assert ca.get(f"/api/contacts/{cid}/consents").json()["marketing_allowed"] is True
    # andere Sperrgründe bleiben; danach wieder manuell erfassbar, Zeitpunkt nie in der Zukunft
    future = (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat()
    r = ca.post(f"/api/contacts/{cid}/consents", json={**body, "obtained_at": future})
    assert r.status_code == 201, r.text
    at = su.execute("SELECT max(at) AS at FROM ccm.consents WHERE contact_id = %s AND method = 'form'", (cid,)).fetchone()["at"]
    assert at <= datetime.now(timezone.utc)


def test_unsubscribe_after_doi_removable_only_with_newer_doi(api, su):
    o = mk(su, mode="internal_only")
    org = o["org"]
    ca = api(o)
    cid = contact(su, org, "re@x.test")
    old = datetime.now(timezone.utc) - timedelta(days=2)
    consent(su, org, cid, "granted", "double_opt_in", at=old)
    su.execute("INSERT INTO ccm.suppressions(org_id, email_hash, reason, scope, at) "
               "VALUES (%s, ccm.email_hash(%s,'re@x.test'), 'unsubscribed', 'marketing', now() - interval '1 day')", (org, org))
    rm = {"email": "re@x.test", "scope": "marketing", "confirm": True}
    assert ca.post("/api/suppressions/remove", json=rm).json()["error"] == "requires_double_opt_in"   # DOI älter als Sperre
    consent(su, org, cid, "granted", "double_opt_in")
    assert ca.post("/api/suppressions/remove", json=rm).json() == {"removed": True}
    det = [r["target_id"] for r in su.execute("SELECT target_id FROM ccm.audit WHERE org_id = %s AND action LIKE 'suppression.%%'",
                                               (org,)).fetchall()]
    assert det == [None]                                          # 12: kein Hash-Präfix im Protokoll


# ------------------------------------------------------------------ 5  Statistik und Gruppenliste
def test_stats_series_rate_limit_and_group_counts(api, su):
    from ccm import app as A
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "s1@x.test")
    camp = campaign(ca)
    send_campaign(ca, camp)
    for j in claim(org):
        with connect("ccm_worker") as w:
            w.execute("SELECT ccm.job_result(%s,'sent','re_' || %s,NULL,NULL)", (j["job_id"], uuid.uuid4().hex))
    today = datetime.now(timezone.utc).date()
    r = su.execute("SELECT ccm.send_stats(%s,NULL,NULL,%s,%s,'UTC',true) AS r",
                   (org, datetime.now(timezone.utc) - timedelta(days=9), datetime.now(timezone.utc) + timedelta(days=1))).fetchone()["r"]
    series = {d["date"]: d for d in r["series"]}
    assert len(r["series"]) == 11 and series[today.isoformat()]["sent"] == 1 and series[today.isoformat()]["sent_campaigns"] == 1
    assert sum(d["sent"] for d in r["series"]) == r["totals"]["sent"] == 1
    ov = ca.get("/api/stats/overview?tz=UTC")
    assert ov.status_code == 200, ov.text
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}/stats?tz=UTC").status_code == 200
    me = su.execute("SELECT user_id FROM ccm.memberships WHERE org_id = %s", (org,)).fetchone()["user_id"]
    for _ in range(60):
        try:
            A.LIMIT.check(f"stats:{me}", 60, 3600)
        except A.Fail:
            break
    r = ca.get("/api/stats/overview?tz=UTC")
    assert r.status_code == 429 and r.json()["error"] == "rate_limited"
    assert ca.get(f"/api/campaigns/{camp['campaign_id']}/stats").status_code == 429


# ------------------------------------------------------------------ 6  Leere Zielgruppe
def test_empty_audience_is_blocker(api, su):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "e1@x.test")
    camp = campaign(ca, audience={"group_ids": [], "tags": []})
    chk = ca.post(f"/api/campaigns/{camp['campaign_id']}/check").json()
    assert "audience_required" in {b["code"] for b in chk["blockers"]} and chk["recipient_count"] == 0
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/send", headers={"Idempotency-Key": str(uuid.uuid4())},
                json={"confirm": {"version": camp["version"], "recipient_count": 0}})
    assert r.status_code == 422
    with connect("ccm_worker") as w:
        assert w.execute("SELECT count(*) AS n FROM ccm.marketing_audience(%s, '{}', '{}')", (org,)).fetchone()["n"] == 0


# ------------------------------------------------------------------ 7  Geplante Nachrichten: Prüfung zum Versandzeitpunkt
def test_scheduled_message_revalidated_at_send(api, su):
    o = mk(su, mode="internal_only", marketing=False)
    org = o["org"]
    seal_sender(su, o)
    cid = contact(su, org, "plan@x.test")
    add_test_recipient(su, org, "plan@x.test")

    def due(mid):
        su.execute("UPDATE ccm.send_jobs SET not_before = now() - interval '1 second', next_attempt_at = now() - interval '1 second' "
                   "WHERE message_id = %s", (mid,))
        jobs = [j for j in claim(org) if j["message_id"] == mid]
        assert len(jobs) == 1
        return jobs[0]

    # in Ordnung: Payload wird gebaut
    ok = due(scheduled_individual(su, o, cid))
    payload, _ = worker_build(org, ok)
    assert payload["to"][0].endswith("plan@x.test>") or payload["to"][0] == "plan@x.test"
    # Testadresse inzwischen entfernt (internal_only)
    mid = scheduled_individual(su, o, cid)
    su.execute("DELETE FROM ccm.test_recipients WHERE org_id = %s", (org,))
    job = due(mid)
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.job_revalidate(%s) AS r", (job["job_id"],)).fetchone()["r"] == "recipient_not_allowed_in_test_mode"
    with pytest.raises(LookupError, match="revalidation_failed"):
        worker_build(org, job)
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.job_result(%s,'failed',NULL,'revalidation_failed',NULL)", (job["job_id"],))
    assert ledger(su, job["job_id"]) == {"email_reserved", "email_released"}
    # Einreihender deaktiviert
    add_test_recipient(su, org, "plan@x.test")
    mid = scheduled_individual(su, o, cid)
    su.execute("UPDATE ccm.memberships SET status = 'disabled' WHERE org_id = %s AND user_id = %s", (org, o["user"]))
    job = due(mid)
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.job_revalidate(%s) AS r", (job["job_id"],)).fetchone()["r"] == "member_inactive"
    su.execute("UPDATE ccm.memberships SET status = 'active', role = 'viewer' WHERE org_id = %s AND user_id = %s", (org, o["user"]))
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.job_revalidate(%s) AS r", (job["job_id"],)).fetchone()["r"] == "permission_missing"
    su.execute("UPDATE ccm.memberships SET role = 'owner' WHERE org_id = %s AND user_id = %s", (org, o["user"]))
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (org,))
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.job_revalidate(%s) AS r", (job["job_id"],)).fetchone()["r"] == "sending_locked"


# ------------------------------------------------------------------ 8  Wiederholungen bei pausierter/abgebrochener Kampagne
def test_paused_campaign_holds_retries_and_cancel_includes_them(api, su):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    subscriber(su, org, "r1@x.test")
    subscriber(su, org, "r2@x.test")
    camp = campaign(ca)
    send_campaign(ca, camp)
    j1, j2 = sorted(claim(org), key=lambda j: j["recipient_norm"])
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.job_result(%s,'retry',NULL,'429',now())", (j1["job_id"],))
    assert ca.post(f"/api/campaigns/{camp['campaign_id']}/pause").json()["status"] == "paused"
    su.execute("UPDATE ccm.send_jobs SET locked_until = now() - interval '1 second' WHERE job_id = %s", (j2["job_id"],))
    su.execute("UPDATE ccm.send_jobs SET next_attempt_at = now() - interval '1 second' WHERE job_id = %s", (j1["job_id"],))
    got = claim(org)
    assert [j["job_id"] for j in got] == [j2["job_id"]]          # nur der abgelaufene Lease (schon beim Provider)
    r = ca.post(f"/api/campaigns/{camp['campaign_id']}/cancel")
    assert r.status_code == 200, r.text
    assert su.execute("SELECT status FROM ccm.send_jobs WHERE job_id = %s", (j1["job_id"],)).fetchone()["status"] == "cancelled"
    assert ledger(su, j1["job_id"]) == {"email_reserved", "email_released"}
    assert su.execute("SELECT status FROM ccm.send_jobs WHERE job_id = %s", (j2["job_id"],)).fetchone()["status"] == "sending"


# ------------------------------------------------------------------ 9  Aktivität und Auskunft mit Kampagnen
def test_activity_and_export_include_campaigns(api, su):
    o = mk(su)
    org = o["org"]
    ca = api(o)
    cid = subscriber(su, org, "act@x.test")
    camp = campaign(ca, subject="Dezember")
    send_campaign(ca, camp)
    act = ca.get(f"/api/contacts/{cid}/activity").json()["messages"]["items"]
    assert len(act) == 1 and act[0]["campaign_id"] == camp["campaign_id"] and act[0]["subject"] == "Dezember"
    assert act[0]["message_id"] is None and act[0]["classification"] == "marketing"
    exp = ca.get(f"/api/contacts/{cid}/data-export").json()
    assert len(exp["messages_received"]) == 1 and exp["messages_received"][0]["campaign_name"] == "News"


# ------------------------------------------------------------------ 10  Kontingente
def test_quotas_contacts_storage_members(api, su):
    o = mk(su, mode="internal_only")
    org = o["org"]
    plan = f"q{uuid.uuid4().hex[:8]}"
    su.execute("INSERT INTO ccm.plans(plan_id, name, monthly_cap, max_members, max_contacts, storage_bytes) VALUES (%s,'Q',100,1,1,10)",
               (plan,))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (plan, org))
    ca = api(o)
    assert ca.post("/api/contacts", json={"email": "q1@x.test"}).status_code == 201
    r = ca.post("/api/contacts", json={"email": "q2@x.test"})
    assert r.status_code == 429 and r.json()["error"] == "limit_reached" and r.json()["details"]["kind"] == "contacts"
    up = ca.post("/api/contacts/imports", files={"file": ("c.csv", b"email\nq1@x.test\nq3@x.test\n", "text/csv")}).json()
    r = ca.post(f"/api/contacts/imports/{up['import_id']}/commit",
                json={"mapping": up["suggested_mapping"], "relationship": "member", "source_note": "Liste"})
    assert r.status_code == 429 and r.json()["details"] == {"kind": "contacts", "limit": 1, "used": 1, "adding": 1, "allowed": False}
    r = ca.post("/api/attachments", files={"file": ("a.txt", b"zwanzig Bytes Text!!", "text/plain")})
    assert r.status_code == 429 and r.json()["details"]["kind"] == "storage_bytes"
    # Reaktivierung über das Mitgliederkontingent hinaus
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm) VALUES ('https://id.test', %s, %s)
                        RETURNING user_id""", (f"q-{uuid.uuid4()}", f"q-{uuid.uuid4().hex[:6]}@x.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, status, granted_by) VALUES (%s,%s,'sender','disabled','t')", (org, uid))
    r = ca.patch(f"/api/org/members/{uid}", json={"status": "active"})
    assert r.status_code == 429 and r.json()["error"] == "limit_reached"
    assert ca.patch(f"/api/org/members/{uid}", json={"role": "viewer"}).status_code == 200     # ohne Reaktivierung erlaubt


# ------------------------------------------------------------------ 11  Kontakt vergessen bricht wartende Jobs ab
def test_forget_cancels_queued_jobs(api, su):
    o = mk(su, mode="internal_only", marketing=False)
    org = o["org"]
    ca = api(o)
    cid = contact(su, org, "vergiss@x.test")
    add_test_recipient(su, org, "vergiss@x.test")
    mid = scheduled_individual(su, o, cid)
    job = su.execute("SELECT job_id FROM ccm.send_jobs WHERE message_id = %s", (mid,)).fetchone()["job_id"]
    r = ca.post(f"/api/contacts/{cid}/forget", json={"confirm_email": "vergiss@x.test"})
    assert r.status_code == 200 and r.json()["anonymised"]["cancelled_jobs"] == 1
    j = su.execute("SELECT status, recipient_norm FROM ccm.send_jobs WHERE job_id = %s", (job,)).fetchone()
    assert j["status"] == "cancelled" and j["recipient_norm"].endswith("@invalid")
    assert ledger(su, job) == {"email_reserved", "email_released"}
    assert su.execute("SELECT state FROM ccm.messages WHERE message_id = %s", (mid,)).fetchone()["state"] == "cancelled"
    assert [j for j in claim(org) if j["job_id"] == job] == []


# ------------------------------------------------------------------ Migration
def test_migration_050_rerunnable(su):
    import pathlib
    sql = (pathlib.Path(__file__).resolve().parent.parent / "sql" / "050_review_fixes.sql").read_text(encoding="utf-8")
    su.execute(sql)
    su.execute(sql)
