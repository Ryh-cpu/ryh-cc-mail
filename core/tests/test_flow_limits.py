"""Härtung Automationen (070) und Veranstaltungsmails (080), Migration 190_flow_limits.sql:
1. eigene Durchsatzgrenzen je Organisation (automation_hourly_sends, event_hourly_sends) -> später erneut, nicht scheitern
2. Ketten von Automationen (Gruppe hinzufügen löst weitere Automation aus): Tiefe begrenzt, keine Schleifen, Abklingzeit
3. Doppelte Ausführung bei parallelen Workern (SKIP LOCKED/Sperren/Idempotenz), Geburtstag je Jahr, Reaktivierung
4. Wiederholungsgrenzen (Automation 72 Versuche, Veranstaltungsmails 48 Versuche bzw. Ablauf, Kampagnenjobs 6 Versuche)
5. Tages-/Monatsgrenzen und Aufwärmstufe gelten auch für Automationen/Veranstaltungen; Freigabe beim Storno
6. Notbremse/Betreiberpause stoppt Automationen und Veranstaltungsmails
7. Fairness: eine große Organisation verdrängt andere nicht (Runden je Organisation in claim_jobs/due-Funktionen)
Kein echter Versand (nur Warteschlange; Resend wird nicht aufgerufen)."""
from __future__ import annotations

import hashlib
import secrets
import uuid

import psycopg
import pytest

from .conftest import connect, make_org
from .test_automation import (SEND, activate, advance, auto_messages, consent, create_auto, detect, group, mk, person, runs,
                              worker)
from .test_events import invite, new_event
from .test_events import process as ev_process
from .test_events import send as ev_send


@pytest.fixture(autouse=True)
def _quiet_orgs(su):
    """Vor und nach jedem Test alle Mandanten sperren: fremde offene Jobs stören claim_jobs-Prüfungen nicht."""
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")
    yield
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE sending_mode <> 'locked'")


def lim(su, org: str, **kw):
    for k, v in kw.items():
        su.execute(f"UPDATE ccm.org_limits SET {k} = %s WHERE org_id = %s", (v, org))


def used_today(su, org: str) -> int:
    return su.execute("SELECT used_today FROM ccm.limits_of(%s)", (org,)).fetchone()["used_today"]


def event_with(su, c, org: str, emails: list[str]) -> dict:
    tag = "t" + uuid.uuid4().hex[:8]
    for e in emails:
        eperson(su, org, e, tag)
    ev = new_event(c)
    invite(c, ev, tags=[tag])
    assert c.post(f"/api/events/{ev['event_id']}/publish").status_code == 200
    return ev


def eperson(su, org, email, tag):
    return su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, first_name, relationship, tags)
                         VALUES (%s,%s,%s,'Lan','member',%s) RETURNING contact_id""",
                      (org, email, email, [tag])).fetchone()["contact_id"]


def mailings(su, ev) -> list[dict]:
    return su.execute("SELECT * FROM ccm.event_mailings WHERE event_id = %s ORDER BY created_at, mailing_id",
                      (ev["event_id"],)).fetchall()


def enroll(c, a, cids):
    r = c.post(f"/api/automations/{a['automation_id']}/enroll", json={"contact_ids": [str(x) for x in cids]})
    assert r.status_code == 200, r.text
    return r.json()


# ======================================================================================= 1. Durchsatzgrenzen
def test_flow_limit_columns_defaults_and_operator_keys(su):
    o = make_org(su, f"fl-{uuid.uuid4().hex[:8]}")
    row = su.execute("SELECT automation_hourly_sends, event_hourly_sends FROM ccm.org_limits WHERE org_id = %s", (o["org"],)).fetchone()
    assert row == {"automation_hourly_sends": 200, "event_hourly_sends": 500}
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE ccm.org_limits SET event_hourly_sends = -1 WHERE org_id = %s", (o["org"],))
    # Betreiber (operator_admin) setzt die Grenzen über die bestehende Aktion 'limits'
    home = make_org(su, f"ops-{uuid.uuid4().hex[:6]}")
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (home["user"],)).fetchone()
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                  VALUES (%s,%s,'Op','operator_admin','test')""", (u["identity_issuer"], u["identity_subject"]))
    tok = secrets.token_urlsafe(32)
    th = hashlib.sha256(tok.encode()).digest()
    su.execute("INSERT INTO ccm.sessions(token_hash, user_id, org_id, expires_at) VALUES (%s,%s,%s, now() + interval '1 hour')",
               (th, home["user"], home["org"]))
    su.execute("""SELECT ccm.admin_org_action(%s, %s, 'limits', '{"automation_hourly_sends": 50, "event_hourly_sends": 0}',
                                              'Ticket 1: Drosselung', NULL)""", (th, o["org"]))
    row = su.execute("SELECT automation_hourly_sends, event_hourly_sends FROM ccm.org_limits WHERE org_id = %s", (o["org"],)).fetchone()
    assert row == {"automation_hourly_sends": 50, "event_hourly_sends": 0}
    with pytest.raises(psycopg.Error, match="ccm:invalid"):
        su.execute("""SELECT ccm.admin_org_action(%s, %s, 'limits', '{"event_hourly_sends": "x"}', 'Ticket 1: Drosselung', NULL)""",
                   (th, o["org"]))
    # Mandant sieht Grenzen und Verbrauch (nur eigene Organisation)
    with connect("ccm_app") as app:
        app.execute("SELECT set_config('ccm.org_id', %s, false)", (o["org"],))
        fl = app.execute("SELECT ccm.flow_limits(%s) AS f", (o["org"],)).fetchone()["f"]
        assert fl["automation"] == {"cap": 50, "used": 0} and fl["event"] == {"cap": 0, "used": 0}
        with pytest.raises(psycopg.Error, match="ccm:forbidden"):
            app.execute("SELECT ccm.flow_limits(%s)", (home["org"],))
    # API-Schlüsselliste (docs/patches/flow-admin-limits.patch)
    from ccm import r_admin
    if "event_hourly_sends" not in r_admin.LIMIT_KEYS:
        pytest.skip("docs/patches/flow-admin-limits.patch noch nicht eingespielt")
    assert {"automation_hourly_sends", "event_hourly_sends"} <= set(r_admin.LIMIT_KEYS)


def test_automation_hourly_limit_defers_without_failing(api, su):
    o = mk(su, marketing=True)
    A = o["org"]
    ca = api(o)
    lim(su, A, automation_hourly_sends=2)
    a = create_auto(ca)
    activate(ca, a)
    cids = [person(su, A, f"r{i}@example.org") for i in range(4)]
    assert enroll(ca, a, cids)["enrolled"] == 4
    advance(A)
    rr = runs(su, a["automation_id"])
    assert len(auto_messages(su, a["automation_id"])) == 2
    deferred = [r for r in rr if r["status"] == "blocked"]
    assert len(deferred) == 2 and all(r["last_reason"] == "flow_limit" and r["attempt"] == 0 for r in deferred)
    # später erneut: frühestens wenn im Stundenfenster wieder Platz ist (älteste Mail + 1 h)
    wait_min = su.execute("SELECT min(extract(epoch FROM (next_at - now())) / 60) AS m FROM ccm.automation_runs WHERE run_id = ANY(%s)",
                          ([r["run_id"] for r in deferred],)).fetchone()["m"]
    assert 55 < wait_min <= 66
    # erneut fällig, aber Fenster noch voll: weiter zurückgestellt, kein Versuch verbraucht
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE automation_id = %s AND status = 'blocked'", (a["automation_id"],))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 2
    assert {r["attempt"] for r in runs(su, a["automation_id"]) if r["status"] == "blocked"} == {0}
    # Fenster vorbei -> Rest geht raus
    su.execute("UPDATE ccm.messages SET queued_at = now() - interval '61 minutes' WHERE automation_id = %s", (a["automation_id"],))
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE automation_id = %s AND status = 'blocked'", (a["automation_id"],))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 4
    assert {r["status"] for r in runs(su, a["automation_id"])} == {"completed"}
    # Marketing-Einzelkampagnen zählen in dieselbe Grenze (je Organisation, nicht je Automation): eine reguläre
    # Automationsmail im Fenster + Grenze 2 -> nur noch eine Kampagne
    su.execute("UPDATE ccm.messages SET queued_at = now() - interval '2 hours' WHERE automation_id = %s", (a["automation_id"],))
    su.execute("""UPDATE ccm.messages SET queued_at = now()
                   WHERE message_id = (SELECT message_id FROM ccm.messages WHERE automation_id = %s LIMIT 1)""", (a["automation_id"],))
    lim(su, A, automation_hourly_sends=2)
    m = create_auto(ca, classification="marketing", name="NL")
    activate(ca, m)
    cm = [person(su, A, f"m{i}@example.org") for i in range(3)]
    for x in cm:
        consent(su, A, x)
    enroll(ca, m, cm)
    advance(A)
    assert su.execute("SELECT count(*) AS n FROM ccm.campaigns WHERE automation_id = %s", (m["automation_id"],)).fetchone()["n"] == 1
    assert [r["last_reason"] for r in runs(su, m["automation_id"]) if r["status"] == "blocked"] == ["flow_limit"] * 2
    # 0 = Automationsversand dieser Organisation angehalten (Betreiber-Schalter je Strom)
    lim(su, A, automation_hourly_sends=0)
    su.execute("UPDATE ccm.messages SET queued_at = now() - interval '2 hours' WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.campaigns SET started_at = now() - interval '2 hours' WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE automation_id = %s", (m["automation_id"],))
    advance(A)
    assert su.execute("SELECT count(*) AS n FROM ccm.campaigns WHERE automation_id = %s", (m["automation_id"],)).fetchone()["n"] == 1


def test_event_hourly_limit_defers_and_due_respects_budget(su, api):
    o = mk(su, marketing=False)
    org = o["org"]
    c = api(o)
    lim(su, org, event_hourly_sends=2)
    ev = event_with(su, c, org, [f"g{i}@x.test" for i in range(5)])
    assert ev_send(c, ev, 5).status_code == 202
    assert sorted(ev_process(org)) == ["queued", "queued"]                       # Fälligkeitsliste nur bis zur Grenze
    assert ev_process(org) == []
    pend = [m for m in mailings(su, ev) if m["status"] == "pending"]
    assert len(pend) == 3
    # direkter (paralleler) Aufruf trotz voller Grenze: zurückgestellt, kein Versuch verbraucht
    with connect("ccm_worker") as w:
        r = w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r", (pend[0]["mailing_id"],)).fetchone()["r"]
    assert r == "deferred"
    m0 = su.execute("SELECT * FROM ccm.event_mailings WHERE mailing_id = %s", (pend[0]["mailing_id"],)).fetchone()
    assert m0["status"] == "pending" and m0["attempts"] == 0 and m0["last_error"] == "flow_limit:event_hourly_sends"
    assert su.execute("SELECT %s > now() + interval '50 minutes' AS ok", (m0["next_attempt_at"],)).fetchone()["ok"]
    # Fenster vorbei -> weiter
    su.execute("UPDATE ccm.event_mailings SET done_at = now() - interval '61 minutes' WHERE event_id = %s AND status = 'queued'",
               (ev["event_id"],))
    su.execute("UPDATE ccm.event_mailings SET next_attempt_at = now() WHERE event_id = %s AND status = 'pending'", (ev["event_id"],))
    assert sorted(ev_process(org)) == ["queued", "queued"]
    # 0 = Veranstaltungsversand angehalten
    lim(su, org, event_hourly_sends=0)
    su.execute("UPDATE ccm.event_mailings SET done_at = now() - interval '2 hours' WHERE event_id = %s AND status = 'queued'",
               (ev["event_id"],))
    assert ev_process(org) == []
    lim(su, org, event_hourly_sends=500)
    assert ev_process(org) == ["queued"]


# ======================================================================================= 2. Ketten und Schleifen
def test_chain_depth_is_limited(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    gs = [group(su, A, f"G{i}") for i in range(6)]
    autos = []
    for i in range(5):
        a = create_auto(ca, name=f"Kette {i}", trigger_type="contact_added_to_group", trigger_config={"group_id": str(gs[i])},
                        steps=[{"type": "add_to_group", "group_id": str(gs[i + 1])}, SEND])
        activate(ca, a)
        autos.append(a)
    cid = person(su, A, "kette@example.org")
    ca.post(f"/api/contact-groups/{gs[0]}/members", json={"contact_ids": [str(cid)]})
    for _ in range(7):
        for a in autos:
            detect(a["automation_id"])
        advance(A)
    depth = {i: [r["depth"] for r in runs(su, a["automation_id"])] for i, a in enumerate(autos)}
    assert depth == {0: [0], 1: [1], 2: [2], 3: [3], 4: []}                       # höchstens 3 Folgestufen
    r3 = runs(su, autos[3]["automation_id"])[0]
    r2 = runs(su, autos[2]["automation_id"])[0]
    assert r3["origin_run_id"] == r2["run_id"] and r3["context"]["origin_run"] == str(r2["run_id"])
    # Mitglied in G4 ist gesetzt (Schritt lief), nur die Folge-Automation wurde nicht eingeschrieben
    assert su.execute("SELECT 1 FROM ccm.contact_group_members WHERE group_id = %s AND contact_id = %s", (gs[4], cid)).fetchone()
    ev = su.execute("SELECT * FROM ccm.ops_events WHERE org_id = %s AND code = 'chain_depth_exceeded'", (A,)).fetchone()
    assert ev and ev["component"] == "automation"
    # direkt (nicht durch eine Automation) hinzugefügt -> wieder Tiefe 0
    c2 = person(su, A, "direkt@example.org")
    ca.post(f"/api/contact-groups/{gs[4]}/members", json={"contact_ids": [str(c2)]})
    assert detect(autos[4]["automation_id"]) == 1
    assert [r["depth"] for r in runs(su, autos[4]["automation_id"])] == [0]


def test_mutual_triggers_do_not_loop(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    g1, g2 = group(su, A, "Eins"), group(su, A, "Zwei")
    a = create_auto(ca, name="A", trigger_type="contact_added_to_group", trigger_config={"group_id": str(g1)},
                    steps=[SEND, {"type": "remove_from_group", "group_id": str(g2)}, {"type": "add_to_group", "group_id": str(g2)}])
    b = create_auto(ca, name="B", trigger_type="contact_added_to_group", trigger_config={"group_id": str(g2)},
                    steps=[SEND, {"type": "remove_from_group", "group_id": str(g1)}, {"type": "add_to_group", "group_id": str(g1)}])
    activate(ca, a)
    activate(ca, b)
    cid = person(su, A, "pingpong@example.org")
    ca.post(f"/api/contact-groups/{g1}/members", json={"contact_ids": [str(cid)]})
    for _ in range(6):
        detect(a["automation_id"])
        detect(b["automation_id"])
        advance(A)
    assert len(runs(su, a["automation_id"])) == 1 and len(runs(su, b["automation_id"])) == 1
    assert len(auto_messages(su, a["automation_id"])) == 1 and len(auto_messages(su, b["automation_id"])) == 1
    # Pause/Reaktivierung sendet nichts erneut
    ca.post(f"/api/automations/{a['automation_id']}/pause")
    activate(ca, a)
    su.execute("DELETE FROM ccm.contact_group_members WHERE group_id = %s AND contact_id = %s", (g1, cid))
    ca.post(f"/api/contact-groups/{g1}/members", json={"contact_ids": [str(cid)]})
    assert detect(a["automation_id"]) == 0
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1


def test_consent_trigger_cooldown(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca, trigger_type="consent_granted")
    activate(ca, a)
    cid = person(su, A, "wieder@example.org")
    consent(su, A, cid)
    assert detect(a["automation_id"]) == 1
    consent(su, A, cid, "withdrawn")
    consent(su, A, cid)                                          # erneut erteilt innerhalb der Abklingzeit (24 h)
    assert detect(a["automation_id"]) == 0
    assert len(runs(su, a["automation_id"])) == 1
    # nach der Abklingzeit löst eine neue Einwilligung wieder aus
    su.execute("UPDATE ccm.automation_runs SET enrolled_at = now() - interval '25 hours' WHERE automation_id = %s", (a["automation_id"],))
    consent(su, A, cid, "withdrawn")
    consent(su, A, cid)
    assert detect(a["automation_id"]) == 1


def test_form_signup_welcome_does_not_loop(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    g = group(su, A, "Newsletter")
    fid = su.execute("""INSERT INTO ccm.signup_forms(org_id, name, consent_text, text_version, group_ids, relationship)
                        VALUES (%s,'NL','{"en":"I agree"}','v1',%s,'member') RETURNING form_id""", (A, [g])).fetchone()["form_id"]
    # Willkommen: Gruppe verlassen und wieder beitreten (würde ohne Schutz sich selbst erneut auslösen)
    a = create_auto(ca, trigger_type="contact_added_to_group", trigger_config={"group_id": str(g)},
                    steps=[SEND, {"type": "remove_from_group", "group_id": str(g)}, {"type": "add_to_group", "group_id": str(g)}])
    c2 = create_auto(ca, name="Einwilligung", trigger_type="consent_granted")
    activate(ca, a)
    activate(ca, c2)
    mail_id = uuid.uuid4()
    r = su.execute("SELECT ccm.form_submit(%s,%s,'neu@example.org','Neu',NULL,'de',%s,%s,NULL,NULL) AS r",
                   (A, fid, mail_id, hashlib.sha256(mail_id.bytes).digest())).fetchone()["r"]
    assert r["result"] == "doi_queued"
    k = su.execute("SELECT contact_id FROM ccm.contacts WHERE org_id = %s AND email_norm = 'neu@example.org'", (A,)).fetchone()["contact_id"]
    su.execute("UPDATE ccm.consent_tokens SET used_at = now() WHERE mail_id = %s", (mail_id,))
    consent(su, A, k)
    assert worker("SELECT ccm.form_signups_confirm(100) AS n")[0]["n"] >= 1
    for _ in range(5):
        detect(a["automation_id"])
        detect(c2["automation_id"])
        advance(A)
    assert len(runs(su, a["automation_id"])) == 1 and len(runs(su, c2["automation_id"])) == 1
    assert len(auto_messages(su, a["automation_id"])) == 1 and len(auto_messages(su, c2["automation_id"])) == 1


# ======================================================================================= 3. Doppelte Ausführung
def test_parallel_workers_do_not_duplicate(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    activate(ca, a)
    cid = person(su, A, "parallel@example.org")
    enroll(ca, a, [cid])
    run_id = runs(su, a["automation_id"])[0]["run_id"]
    # Automation: Worker 1 hält den Lauf (offene Transaktion), Worker 2 überspringt ihn (SKIP LOCKED)
    with connect("ccm_worker") as w1, connect("ccm_worker") as w2:
        with w1.transaction():
            r1 = w1.execute("SELECT ccm.automation_advance(%s) AS r", (run_id,)).fetchone()["r"]
            r2 = w2.execute("SELECT ccm.automation_advance(%s) AS r", (run_id,)).fetchone()["r"]
            assert r1["sent"] == 1 and r2 == {"skipped": True}
        assert w2.execute("SELECT ccm.automation_advance(%s) AS r", (run_id,)).fetchone()["r"] == {"skipped": True}
    assert len(auto_messages(su, a["automation_id"])) == 1
    # Erneuter Schritt nach Rücksetzen (z. B. Absturz nach dem Einreihen): Idempotenzschlüssel -> keine zweite Nachricht
    su.execute("UPDATE ccm.automation_runs SET status = 'active', step_index = 0, next_at = now() WHERE run_id = %s", (run_id,))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1

    # Veranstaltung: Worker 1 hält die Zeile, Worker 2 wartet (Sperre) und findet danach nichts mehr zu tun
    c = api(o)
    ev = event_with(su, c, A, ["ev1@x.test"])
    assert ev_send(c, ev, 1).status_code == 202
    mg = mailings(su, ev)[0]
    with connect("ccm_worker") as w1, connect("ccm_worker") as w2:
        with w1.transaction():
            assert w1.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r",
                              (mg["mailing_id"],)).fetchone()["r"] == "queued"
            w2.execute("SET lock_timeout = '300ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                w2.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL)", (mg["mailing_id"],))
        assert w2.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r",
                          (mg["mailing_id"],)).fetchone()["r"] == "noop"
    assert su.execute("SELECT count(*) AS n FROM ccm.messages m JOIN ccm.message_recipients r USING (message_id) "
                      "WHERE m.org_id = %s AND r.email_norm = 'ev1@x.test'", (A,)).fetchone()["n"] == 1

    # Versandjobs: zwei Worker erhalten nie denselben Job
    with connect("ccm_worker") as w1, connect("ccm_worker") as w2:
        with w1.transaction():
            j1 = {j["job_id"] for j in w1.execute("SELECT * FROM ccm.claim_jobs(50, '1 minute')").fetchall()}
            j2 = {j["job_id"] for j in w2.execute("SELECT * FROM ccm.claim_jobs(50, '1 minute')").fetchall()}
    assert len(j1) == 2 and not (j1 & j2)


def test_event_retry_respects_backoff_on_parallel_call(su, api):
    o = mk(su)
    org = o["org"]
    c = api(o)
    ev = event_with(su, c, org, ["bo@x.test"])
    assert ev_send(c, ev, 1).status_code == 202
    mg = mailings(su, ev)[0]
    su.execute("UPDATE ccm.event_mailings SET next_attempt_at = now() + interval '1 hour', attempts = 1 WHERE mailing_id = %s",
               (mg["mailing_id"],))
    with connect("ccm_worker") as w:
        assert w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r",
                         (mg["mailing_id"],)).fetchone()["r"] == "noop"
    assert mailings(su, ev)[0]["status"] == "pending"


def test_birthday_and_reminders_once(api, su):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca, name="Geburtstag", trigger_type="birthday", trigger_config={"send_hour": 0})
    activate(ca, a)
    b = person(su, A, "bday@example.org")
    su.execute("""UPDATE ccm.contacts SET birthday = ((now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date - interval '20 years')::date
                   WHERE contact_id = %s""", (b,))
    assert detect(a["automation_id"]) == 1
    advance(A)
    # Pause + Reaktivierung am selben Tag: kein zweiter Geburtstagsgruß
    ca.post(f"/api/automations/{a['automation_id']}/pause")
    activate(ca, a)
    assert detect(a["automation_id"]) == 0
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1
    # zwei Worker erkennen gleichzeitig: SKIP LOCKED auf der Automation
    su.execute("UPDATE ccm.automations SET checkpoint = NULL WHERE automation_id = %s", (a["automation_id"],))
    with connect("ccm_worker") as w1, connect("ccm_worker") as w2:
        with w1.transaction():
            w1.execute("SELECT ccm.automation_detect(%s)", (a["automation_id"],))
            assert w2.execute("SELECT ccm.automation_detect(%s) AS n", (a["automation_id"],)).fetchone()["n"] == 0
    assert len(runs(su, a["automation_id"])) == 1


# ======================================================================================= 4. Wiederholungsgrenzen
def test_retry_caps(api, su):
    o = mk(su, marketing=True)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    activate(ca, a)
    cid = person(su, A, "cap@example.org")
    enroll(ca, a, [cid])
    su.execute("UPDATE ccm.orgs SET sending_mode = 'locked' WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.automation_runs SET attempt = 71 WHERE automation_id = %s", (a["automation_id"],))
    advance(A)
    r = runs(su, a["automation_id"])[0]
    assert r["status"] == "failed" and r["attempt"] == 72 and r["last_reason"] == "blocked_too_long:sending_locked"
    su.execute("UPDATE ccm.orgs SET sending_mode = 'live' WHERE org_id = %s", (A,))

    # Veranstaltungsmail: höchstens 48 Versuche, dann failed mit Code
    c = api(o)
    ev = event_with(su, c, A, ["evcap@x.test", "evcap2@x.test"])
    assert ev_send(c, ev, 2).status_code == 202
    m1, m2 = mailings(su, ev)
    lim(su, A, monthly_cap_override=0)
    su.execute("UPDATE ccm.event_mailings SET attempts = 47 WHERE mailing_id = %s", (m1["mailing_id"],))
    with connect("ccm_worker") as w:
        r1 = w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r", (m1["mailing_id"],)).fetchone()["r"]
        r2 = w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r", (m2["mailing_id"],)).fetchone()["r"]
    assert r1 == "failed:too_many_attempts" and r2 == "retry"
    x1 = su.execute("SELECT * FROM ccm.event_mailings WHERE mailing_id = %s", (m1["mailing_id"],)).fetchone()
    assert x1["status"] == "failed" and x1["last_error"].startswith("too_many_attempts:limit_reached") and x1["attempts"] == 48
    # Rückstellung mit wachsendem Abstand (Monatsgrenze hat keinen Rücksetzzeitpunkt)
    x2 = su.execute("SELECT *, extract(epoch FROM next_attempt_at - now()) / 60 AS wait FROM ccm.event_mailings WHERE mailing_id = %s",
                    (m2["mailing_id"],)).fetchone()
    assert x2["status"] == "pending" and x2["last_error"] == "limit_reached:monthly" and 14 < x2["wait"] <= 16
    su.execute("UPDATE ccm.event_mailings SET attempts = 4, next_attempt_at = now() WHERE mailing_id = %s", (m2["mailing_id"],))
    with connect("ccm_worker") as w:
        w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL)", (m2["mailing_id"],))
    wait = su.execute("SELECT extract(epoch FROM next_attempt_at - now()) / 60 AS w FROM ccm.event_mailings WHERE mailing_id = %s",
                      (m2["mailing_id"],)).fetchone()["w"]
    assert 230 < wait <= 241                                                       # 15 min * 2^4
    # unerwarteter Fehler im Worker (event_mailing_done 'pending') zählt ebenfalls
    su.execute("UPDATE ccm.event_mailings SET attempts = 47 WHERE mailing_id = %s", (m2["mailing_id"],))
    assert worker("SELECT ccm.event_mailing_done(%s,'pending','error:X') AS s", (m2["mailing_id"],))[0]["s"] == "failed"
    # Ablauf: Erinnerungen nach 24 h, Einladungen/Absagen erst nach 72 h (Tages-/Durchsatzgrenzen brauchen mehr als einen Tag)
    lim(su, A, monthly_cap_override=None)
    ev2 = event_with(su, c, A, ["old1@x.test"])
    assert ev_send(c, ev2, 1).status_code == 202
    inv = mailings(su, ev2)[0]
    su.execute("""INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, offset_hours, created_by, created_at)
                  VALUES (%s,%s,%s,'reminder',%s,24,%s, now() - interval '30 hours')""",
               (A, ev2["event_id"], inv["invitee_id"], f"evrem:{ev2['event_id']}:24:{inv['invitee_id']}", o["user"]))
    su.execute("UPDATE ccm.event_mailings SET created_at = now() - interval '30 hours', last_error = 'limit_reached:daily' "
               "WHERE mailing_id = %s", (inv["mailing_id"],))
    worker("SELECT ccm.event_schedule_reminders()")
    st = {m["kind"]: (m["status"], m["last_error"]) for m in mailings(su, ev2)}
    assert st["invitation"] == ("pending", "limit_reached:daily") and st["reminder"] == ("failed", "expired")
    su.execute("UPDATE ccm.event_mailings SET created_at = now() - interval '73 hours' WHERE mailing_id = %s", (inv["mailing_id"],))
    worker("SELECT ccm.event_schedule_reminders()")
    x = su.execute("SELECT status, last_error FROM ccm.event_mailings WHERE mailing_id = %s", (inv["mailing_id"],)).fetchone()
    assert x == {"status": "failed", "last_error": "expired:limit_reached:daily"}

    # Einzel-Kampagne einer Automation: Versandjob höchstens 6 Versuche, danach failed und Kontingent frei
    m = create_auto(ca, classification="marketing", name="NL")
    activate(ca, m)
    k = person(su, A, "nl@example.org")
    consent(su, A, k)
    enroll(ca, m, [k])
    advance(A)
    j = su.execute("""SELECT j.* FROM ccm.send_jobs j JOIN ccm.campaigns c USING (campaign_id) WHERE c.automation_id = %s""",
                   (m["automation_id"],)).fetchone()
    before = used_today(su, A)
    su.execute("UPDATE ccm.send_jobs SET status = 'sending', attempts = 6, first_attempt_at = now() WHERE job_id = %s", (j["job_id"],))
    worker("SELECT ccm.job_result(%s,'retry',NULL,'http_500',now())", (j["job_id"],))
    assert su.execute("SELECT status FROM ccm.send_jobs WHERE job_id = %s", (j["job_id"],)).fetchone()["status"] == "failed"
    assert used_today(su, A) == before - 1


# ======================================================================================= 5. Kontingente
def test_quotas_apply_to_flows_and_release_on_cancel(api, su):
    o = mk(su, marketing=True)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    activate(ca, a)
    cids = [person(su, A, f"q{i}@example.org") for i in range(2)]
    lim(su, A, contract_daily_cap=1)
    enroll(ca, a, cids)
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1 and used_today(su, A) == 1
    blocked = [r for r in runs(su, a["automation_id"]) if r["status"] == "blocked"]
    assert len(blocked) == 1 and blocked[0]["last_reason"] == "limit_reached" and blocked[0]["attempt"] == 1
    # Marketing-Automation ebenfalls über die Tagesgrenze (campaign_blockers)
    m = create_auto(ca, classification="marketing", name="NL")
    activate(ca, m)
    k = person(su, A, "nlq@example.org")
    consent(su, A, k)
    enroll(ca, m, [k])
    advance(A)
    assert not su.execute("SELECT 1 FROM ccm.campaigns WHERE automation_id = %s", (m["automation_id"],)).fetchone()
    assert runs(su, m["automation_id"])[0]["last_reason"] == "limit_reached"
    # Monatsgrenze erreicht: weder Automation noch Veranstaltung umgehen sie
    lim(su, A, contract_daily_cap=None, monthly_cap_override=1)
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE org_id = %s AND status = 'blocked'", (A,))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1 and used_today(su, A) == 1
    c = api(o)
    ev = event_with(su, c, A, ["evq@x.test"])
    assert ev_send(c, ev, 1).status_code == 202
    assert ev_process(A) == ["retry"]
    assert mailings(su, ev)[0]["last_error"] == "limit_reached:monthly"
    # Veranstaltungsmails zählen gegen die Tagesgrenze; Storno der Veranstaltung gibt das Kontingent frei
    lim(su, A, monthly_cap_override=None)
    su.execute("UPDATE ccm.event_mailings SET next_attempt_at = now() WHERE event_id = %s", (ev["event_id"],))
    before = used_today(su, A)
    assert ev_process(A) == ["queued"]
    assert used_today(su, A) == before + 1
    assert c.post(f"/api/events/{ev['event_id']}/cancel", json={"notify": False}).json()["result"]["stopped_jobs"] == 1
    assert used_today(su, A) == before
    # Aufwärmstufe: Stundengrenze gilt in claim_jobs auch für Automations-/Veranstaltungsmails
    su.execute("UPDATE ccm.orgs SET sending_mode = 'live' WHERE org_id = %s", (A,))
    stage1_hourly = su.execute("SELECT hourly_cap FROM ccm.warmup_stages WHERE stage = 1").fetchone()["hourly_cap"]
    msg = auto_messages(su, a["automation_id"])[0]
    su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, recipient_norm, status, sent_at)
                  SELECT %s, %s, 'individual', 'w' || g || '@example.org', 'sent', now() FROM generate_series(1, %s) g""",
               (A, msg["message_id"], stage1_hourly))
    jobs = [j for j in worker("SELECT * FROM ccm.claim_jobs(50, '1 minute')") if j["org_id"] == A]
    assert jobs == []


# ======================================================================================= 6. Notbremse / Betreiberpause
@pytest.mark.parametrize("how", ["operator", "brake"])
def test_kill_switch_stops_flows(api, su, how):
    o = mk(su)
    A = o["org"]
    ca = api(o)
    a = create_auto(ca)
    activate(ca, a)
    enroll(ca, a, [person(su, A, "ks@example.org")])
    c = api(o)
    ev = event_with(su, c, A, ["ksev@x.test"])
    assert ev_send(c, ev, 1).status_code == 202
    if how == "operator":
        su.execute("UPDATE ccm.orgs SET status = 'paused' WHERE org_id = %s", (A,))
        su.execute("UPDATE ccm.org_limits SET paused_reason = 'operator', paused_at = now() WHERE org_id = %s", (A,))
    else:   # automatische Notbremse (Bounce-/Beschwerdequote): Status bleibt active
        su.execute("UPDATE ccm.org_limits SET paused_reason = 'complaint_rate', paused_at = now() WHERE org_id = %s", (A,))
    assert advance(A) == []
    assert ev_process(A) == []
    assert runs(su, a["automation_id"])[0]["attempt"] == 0                       # Pause verbraucht keine Versuche
    assert not auto_messages(su, a["automation_id"])
    # direkter Aufruf (z. B. Lauf war schon vergeben): kein Versand, keine Versuche
    with connect("ccm_worker") as w:
        r = w.execute("SELECT ccm.automation_advance(%s) AS r", (runs(su, a["automation_id"])[0]["run_id"],)).fetchone()["r"]
        assert r["status"] == "blocked" and r["reason"] == "org_paused"
        assert w.execute("SELECT ccm.event_process_mailing(%s,'S','<p>x</p>',NULL,NULL) AS r",
                         (mailings(su, ev)[0]["mailing_id"],)).fetchone()["r"] == "retry"
    assert runs(su, a["automation_id"])[0]["attempt"] == 0
    assert not auto_messages(su, a["automation_id"])
    # Freigabe: läuft weiter
    su.execute("UPDATE ccm.orgs SET status = 'active' WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.org_limits SET paused_reason = NULL, paused_at = NULL WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.automation_runs SET next_at = now() WHERE org_id = %s", (A,))
    su.execute("UPDATE ccm.event_mailings SET next_attempt_at = now() WHERE org_id = %s", (A,))
    advance(A)
    assert len(auto_messages(su, a["automation_id"])) == 1
    assert ev_process(A) == ["queued"]


# ======================================================================================= 7. Fairness
def _distinct(su, sql: str) -> int:
    return su.execute(sql).fetchone()["n"]


def test_fair_claim_across_orgs(api, su):
    big, small = mk(su), mk(su)
    # Versandjobs: große Organisation mit 60 älteren Jobs, kleine mit einem neueren
    for o, n, age in ((big, 60, "10 minutes"), (small, 1, "1 minute")):
        mid = su.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, declaration_regular, subject, body_html,
                                                     state, sender_id, queued_by, queued_at)
                            VALUES (%s,%s,'individual','regular',true,'S','<p>x</p>','queued',%s,%s,now()) RETURNING message_id""",
                         (o["org"], o["user"], o["sender"], o["user"])).fetchone()["message_id"]
        su.execute("""INSERT INTO ccm.send_jobs(org_id, message_id, kind, recipient_norm, next_attempt_at)
                      SELECT %s, %s, 'individual', 'f' || g || '@example.org', now() - %s::interval + g * interval '1 ms'
                        FROM generate_series(1, %s) g""", (o["org"], mid, age, n))
    su.execute("UPDATE ccm.org_limits SET warmup_stage = 10 WHERE org_id IN (%s,%s)", (big["org"], small["org"]))
    got = worker("SELECT * FROM ccm.claim_jobs(10, '1 minute')")
    assert small["org"] in {j["org_id"] for j in got}
    assert len(got) == 10 and sum(j["org_id"] == big["org"] for j in got) == 9

    # Veranstaltungsmails: gleiche Lage
    evs = {}
    for o, n, age in ((big, 60, "10 minutes"), (small, 1, "1 minute")):
        e = su.execute("""INSERT INTO ccm.events(org_id, title, starts_at, ends_at, status, created_by, reminder_user, published_at)
                          VALUES (%s,'Fest', now() + interval '5 days', now() + interval '5 days 2 hours','published',%s,%s,now())
                          RETURNING event_id""", (o["org"], o["user"], o["user"])).fetchone()["event_id"]
        su.execute("""INSERT INTO ccm.event_invitees(org_id, event_id, email_norm, token_hash)
                      SELECT %s, %s, 'i' || g || '@x.test', public.digest(gen_random_uuid()::text, 'sha256') FROM generate_series(1, %s) g""",
                   (o["org"], e, n))
        su.execute("""INSERT INTO ccm.event_mailings(org_id, event_id, invitee_id, kind, idem_key, created_by, next_attempt_at)
                      SELECT %s, %s, i.invitee_id, 'invitation', 'evinv:' || i.invitee_id, %s, now() - %s::interval
                        FROM ccm.event_invitees i WHERE i.event_id = %s""", (o["org"], e, o["user"], age, e))
        evs[o["org"]] = e
    n_orgs = _distinct(su, """SELECT count(DISTINCT org_id) AS n FROM ccm.event_mailings
                               WHERE status = 'pending' AND next_attempt_at <= now()""")
    if n_orgs > 50:
        pytest.skip("zu viele fremde offene Veranstaltungsmails in der Testdatenbank")
    got = worker("SELECT * FROM ccm.event_due_mailings(%s)", (max(n_orgs, 5),))
    assert small["org"] in {m["org_id"] for m in got}

    # Automationsläufe
    for o, n, age in ((big, 60, "10 minutes"), (small, 1, "1 minute")):
        aid = su.execute("""INSERT INTO ccm.automations(org_id, name, trigger_type, classification, owner_user_id, status, created_by,
                                                        steps, activated_at)
                            VALUES (%s,'X','manual','regular',%s,'active',%s,'[{"type":"end"}]',now()) RETURNING automation_id""",
                         (o["org"], o["user"], o["user"])).fetchone()["automation_id"]
        su.execute("""INSERT INTO ccm.contacts(org_id, email, email_norm, relationship)
                      SELECT %s, 'p' || g || '@x.test', 'p' || g || '@x.test', 'member' FROM generate_series(1, %s) g""", (o["org"], n))
        su.execute("""INSERT INTO ccm.automation_runs(org_id, automation_id, contact_id, instance_key, next_at)
                      SELECT %s, %s, c.contact_id, 'manual:x', now() - %s::interval FROM ccm.contacts c
                       WHERE c.org_id = %s AND c.email_norm LIKE 'p%%@x.test'""", (o["org"], aid, age, o["org"]))
    n_orgs = _distinct(su, """SELECT count(DISTINCT r.org_id) AS n FROM ccm.automation_runs r JOIN ccm.automations a USING (automation_id)
                               WHERE r.status IN ('active','blocked') AND r.next_at <= now() AND a.status = 'active'""")
    if n_orgs > 50:
        pytest.skip("zu viele fremde fällige Läufe in der Testdatenbank")
    got = worker("SELECT * FROM ccm.automation_due_runs(%s)", (max(n_orgs, 5),))
    assert small["org"] in {r["org_id"] for r in got}
