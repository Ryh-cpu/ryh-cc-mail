"""Strang Controlling (198_controlling.sql, r_controlling, w_controlling): Erfassung (Idempotenz, Stundendrossel, Monatswechsel,
Einfrieren, Pilot), Preisversionen (gültig_ab, Wechsel mitten im Monat), Währungsumrechnung, Rundung, Umlage, Deckungsbeitrag/
Marge, geschätzt vs. tatsächlich, Warnungen (unwirtschaftlich, Anstieg, Kontingent; idempotent), Rechte (support/readonly ohne
Kosten, Mandant 404, ohne MFA 403), Mandanten sehen Preise erst nach Freigabe, keine Buchung.

Die Testdatenbank wird von allen Tests geteilt. Globale Controlling-Daten (Preise, Kurse, Einstellungen, Rechnungen, erfasste
Monate) setzt jeder Test hier zurück (_clean); Berichte mit festen Zahlen nutzen eigene historische Monate."""
from __future__ import annotations

import csv
import io
import pathlib
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, make_org

REASON = "Ticket 815: Controlling-Pflege"
P = "/api/admin/controlling"
CTL_TABLES = ("ctl_alerts", "provider_invoices", "ctl_org_pricing", "org_price_agreements", "addon_prices", "plan_prices",
              "ctl_config", "fx_rates", "cost_prices", "usage_daily", "usage_monthly", "ctl_org_months")


@pytest.fixture(scope="module", autouse=True)
def _migration_198(schema):
    """Wiederholbarkeit: 198 zweimal erneut einspielen (mit Organisation 'sheslays', die die Migration besonders behandelt)."""
    from .conftest import SUPER
    sql = (pathlib.Path(__file__).resolve().parent.parent / "sql" / "198_controlling.sql").read_text(encoding="utf-8")
    with psycopg.connect(SUPER, autocommit=True, row_factory=dict_row) as c:
        if not c.execute("SELECT 1 FROM ccm.orgs WHERE org_id = 'sheslays'").fetchone():
            make_org(c, "sheslays")
        c.execute(sql)
        c.execute(sql)


@pytest.fixture(autouse=True)
def _clean(su, monkeypatch):
    monkeypatch.delenv("CCM_ADMIN_ALLOW_NO_MFA", raising=False)
    su.execute("SET session_replication_role = replica")        # Unveränderlichkeits-Trigger nur für das Aufräumen umgehen
    for t in CTL_TABLES:
        su.execute(f"DELETE FROM ccm.{t} WHERE NOT (org_id = 'sheslays')" if t == "org_price_agreements" else f"DELETE FROM ccm.{t}")
    su.execute("RESET session_replication_role")
    yield


def _operator(su, o: dict, role: str):
    u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (o["user"],)).fetchone()
    su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                  VALUES (%s,%s,%s,%s,'test')""", (u["identity_issuer"], u["identity_subject"], f"Op {role}", role))


@pytest.fixture()
def opc(su, api):
    """opc(role, mfa) -> TestClient eines Betreibers (eigene Heimat-Organisation)."""
    def make(role: str = "operator_admin", mfa: bool = True):
        o = make_org(su, f"cop-{uuid.uuid4().hex[:6]}")
        c = api(o, "viewer")
        _operator(su, o, role)
        su.execute("UPDATE ccm.sessions SET mfa = %s WHERE user_id = %s", (mfa, o["user"]))
        return c
    return make


def _org(su, prefix: str = "ctl") -> dict:
    return make_org(su, f"{prefix}-{uuid.uuid4().hex[:6]}")


def _om(su, org: str, month: str, plan: str = "pilot", addons=()):
    su.execute("INSERT INTO ccm.ctl_org_months(org_id, month, plan_id, addons, computed_at) VALUES (%s,%s,%s,%s, now())",
               (org, month + "-01", plan, list(addons)))


def _um(su, org: str, month: str, metric: str, qty: int, dim: str = "", source: str = "ledger"):
    su.execute("INSERT INTO ccm.usage_monthly(org_id, month, metric, dimension, quantity, source) VALUES (%s,%s,%s,%s,%s,%s)",
               (org, month + "-01", metric, dim, qty, source))


def _cost(su, cost_type: str, cur: str, micros: int, valid_from: str, dim: str = "", percent_bp=None, allocation=None, org=None):
    su.execute("""INSERT INTO ccm.cost_prices(cost_type, dimension, currency, unit_price_micros, percent_bp, allocation, org_id,
                                              valid_from, created_by, reason)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'test',%s)""",
               (cost_type, dim, cur, micros, percent_bp, allocation, org, valid_from, REASON))


def _fx(su, base: str, quote: str, rate: str, valid_from: str):
    su.execute("INSERT INTO ccm.fx_rates(base, quote, rate, valid_from, created_by, reason) VALUES (%s,%s,%s,%s,'test',%s)",
               (base, quote, rate, valid_from, REASON))


def _month(offset: int = 0) -> str:
    d = datetime.now(timezone.utc).date().replace(day=1)
    for _ in range(-offset):
        d = (d - timedelta(days=1)).replace(day=1)
    return d.strftime("%Y-%m")


def _q(su, org: str, month: str, metric: str, dim: str = ""):
    r = su.execute("SELECT quantity, source FROM ccm.usage_monthly WHERE org_id = %s AND month = %s AND metric = %s AND dimension = %s",
                   (org, month + "-01", metric, dim)).fetchone()
    return (r["quantity"], r["source"]) if r else None


def _worker():
    return psycopg.connect(_dsn("ccm_worker"), row_factory=dict_row, autocommit=True)


# ------------------------------------------------------------------ Erfassung
def test_collect_idempotent_month_change_and_freeze(su, opc):
    adm = opc()
    e = _org(su)
    org, cur_m, prev_m = e["org"], _month(0), _month(-1)
    su.execute("""UPDATE ccm.orgs SET created_at = ((date_trunc('month', now() AT TIME ZONE 'UTC') - interval '1 month'
                                                    + interval '1 day') AT TIME ZONE 'UTC') WHERE org_id = %s""", (org,))
    su.execute("""INSERT INTO ccm.usage_ledger(org_id, at, kind, quantity) VALUES
                    (%s, ((date_trunc('month', now() AT TIME ZONE 'UTC') - interval '1 month' + interval '5 days') AT TIME ZONE 'UTC'),
                     'email_sent', 3),
                    (%s, now(), 'email_sent', 2), (%s, now(), 'email_received', 4), (%s, now(), 'email_reserved', 2)""",
               (org, org, org, org))
    mid = su.execute("""INSERT INTO ccm.system_mails(org_id, to_email, kind) VALUES (%s, 'x@example.org', 'doi_confirm')
                        RETURNING mail_id""", (org,)).fetchone()["mail_id"]
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity, job_id) VALUES (%s, 'email_sent', 1, %s)", (org, mid))
    su.execute("""INSERT INTO ccm.ai_usage(org_id, month, feature, requests, tokens_in, tokens_out) VALUES
                    (%s, %s, 'translate', 2, 100, 50), (%s, %s, 'compose', 1, 10, 20)""", (org, cur_m + "-01", org, cur_m + "-01"))
    su.execute("""INSERT INTO ccm.attachments(org_id, direction, filename, content_type, size, sha256, data)
                  VALUES (%s, 'out', 'a.txt', 'text/plain', 1000, '\\x00', '\\x00')""", (org,))

    r = adm.post(P + "/collect", json={"reason": REASON, "org_id": org})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["org_id"] == org and body["frozen_months"] == [prev_m] and body["changed"] > 0
    # Vormonat (Erst-Nachberechnung) eingefroren, nur Flussgrößen
    assert _q(su, org, prev_m, "emails_sent_regular") == (3, "ledger")
    assert _q(su, org, prev_m, "members") is None
    assert su.execute("SELECT frozen FROM ccm.ctl_org_months WHERE org_id = %s AND month = %s",
                      (org, prev_m + "-01")).fetchone()["frozen"] is True
    # laufender Monat
    assert _q(su, org, cur_m, "emails_sent_regular") == (2, "ledger")
    assert _q(su, org, cur_m, "emails_system_other") == (1, "ledger")
    assert _q(su, org, cur_m, "emails_received") == (4, "ledger")
    assert _q(su, org, cur_m, "ai_tokens_in") == (110, "ai_usage")
    assert _q(su, org, cur_m, "ai_tokens_out") == (70, "ai_usage")
    assert _q(su, org, cur_m, "ai_requests", "translate") == (2, "ai_usage")
    assert _q(su, org, cur_m, "translation_tokens") == (150, "ai_usage")
    assert _q(su, org, cur_m, "storage_attachments_bytes") == (1000, "db")
    assert _q(su, org, cur_m, "storage_mailboxes_bytes") == (0, "db")          # keine Postfächer: echte 0
    assert _q(su, org, cur_m, "storage_total_bytes") == (1000, "db")
    assert _q(su, org, cur_m, "members") == (1, "db")
    assert _q(su, org, cur_m, "domains_sending") == (1, "db")

    # idempotent: nochmals ohne neue Daten -> keine Änderung
    assert adm.post(P + "/collect", json={"reason": REASON, "org_id": org}).json()["changed"] == 0
    # nachträgliche Buchung im eingefrorenen Monat ändert ihn nicht; laufender Monat wird fortgeschrieben
    su.execute("""INSERT INTO ccm.usage_ledger(org_id, at, kind, quantity) VALUES
                    (%s, ((date_trunc('month', now() AT TIME ZONE 'UTC') - interval '1 month' + interval '6 days') AT TIME ZONE 'UTC'),
                     'email_sent', 10), (%s, now(), 'email_sent', 5)""", (org, org))
    body = adm.post(P + "/collect", json={"reason": REASON, "org_id": org}).json()
    assert body["frozen_months"] == [] and body["changed"] == 1
    assert _q(su, org, prev_m, "emails_sent_regular") == (3, "ledger")
    assert _q(su, org, cur_m, "emails_sent_regular") == (7, "ledger")
    # eingefrorene Monate sind gesperrt
    with pytest.raises(psycopg.errors.RaiseException, match="invalid_state"):
        su.execute("UPDATE ccm.usage_monthly SET quantity = 99 WHERE org_id = %s AND month = %s", (org, prev_m + "-01"))
    # Tagesstand: Flussgröße als Tageszuwachs
    d = su.execute("SELECT quantity, mtd FROM ccm.usage_daily WHERE org_id = %s AND day = (now() AT TIME ZONE 'UTC')::date "
                   "AND metric = 'emails_sent_regular'", (org,)).fetchone()
    assert d["mtd"] == 7
    # Verbrauch lesen (Betreiber, Verlauf einer Organisation)
    ro = opc("operator_readonly")
    rows = {x["org_id"]: x for x in ro.get(P + "/usage").json()["items"]}
    assert rows[org]["metrics"]["emails_sent_regular"] == {"quantity": 7, "source": "ledger"}
    assert rows[org]["ai_features"]["translate"] == {"requests": 2, "tokens_in": 100, "tokens_out": 50}
    assert [x["org_id"] for x in ro.get(P + "/usage", params={"month": prev_m, "org_id": org}).json()["items"]] == [org]
    h = ro.get(f"{P}/usage/{org}", params={"months": 6}).json()
    assert [m["month"] for m in h["months"]] == [cur_m, prev_m] and h["months"][1]["frozen"] is True
    assert h["daily"][0]["metrics"]["emails_sent_regular"] >= 0
    assert ro.get(f"{P}/usage/unknown-org").status_code == 404
    assert ro.get(f"{P}/usage/{org}", params={"months": 99}).status_code == 422
    assert ro.get(P + "/usage", params={"month": "2026-13"}).status_code == 422
    assert ro.get(P + "/usage", params={"month": "21-01"}).json()["error"] == "invalid"
    assert adm.post(P + "/collect", json={"reason": REASON, "org_id": "nope-org"}).status_code == 404


def test_mailbox_storage_sources(su, opc):
    """Ohne Mailserver-Messung: 0 mit Quelle unavailable (nie geschätzt); teilweise gemessen: partial."""
    o = _org(su)
    org = o["org"]
    dom = su.execute("""INSERT INTO ccm.mail_domains(org_id, domain, purpose, verify_token) VALUES (%s, %s, 'business', %s)
                        RETURNING domain_id""", (org, f"{org}.example", "a" * 32)).fetchone()["domain_id"]
    for lp in ("info", "team"):
        su.execute("""INSERT INTO ccm.mailboxes(org_id, domain_id, local_part, address, kind, display_name, quota_bytes)
                      VALUES (%s,%s,%s,%s,'shared','Box',52428800)""", (org, dom, lp, f"{lp}@{org}.example"))
    su.execute("SELECT ccm.ctl_collect_now(%s)", (org,))
    m = _month(0)
    assert _q(su, org, m, "storage_mailboxes_bytes") == (0, "unavailable")
    assert _q(su, org, m, "storage_total_bytes")[1] == "partial"
    assert _q(su, org, m, "mailboxes") == (2, "db") and _q(su, org, m, "domains_mail") == (1, "db")
    su.execute("UPDATE ccm.mailboxes SET used_bytes = 500, usage_at = now() WHERE org_id = %s AND local_part = 'info'", (org,))
    su.execute("SELECT ccm.ctl_collect_org(%s, %s)", (org, m + "-01"))
    assert _q(su, org, m, "storage_mailboxes_bytes") == (500, "partial")
    su.execute("UPDATE ccm.mailboxes SET used_bytes = 700, usage_at = now() WHERE org_id = %s AND local_part = 'team'", (org,))
    su.execute("SELECT ccm.ctl_collect_org(%s, %s)", (org, m + "-01"))
    assert _q(su, org, m, "storage_mailboxes_bytes") == (1200, "mailserver")
    assert _q(su, org, m, "storage_total_bytes") == (1200, "db")


def test_worker_round_hourly_and_idempotent(su, monkeypatch):
    from ccm import db, w_controlling
    from psycopg_pool import ConnectionPool
    o = _org(su)
    org, m = o["org"], _month(0)
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity) VALUES (%s, 'email_sent', 4)", (org,))
    monkeypatch.setattr(w_controlling, "BATCH", 100000)
    pool = ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    old, db._pool = db._pool, pool
    try:
        assert w_controlling.collect_round(force=True) > 0
        assert _q(su, org, m, "emails_sent_regular") == (4, "ledger")
        assert w_controlling.collect_round() == 0                        # Runde gedrosselt
        su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity) VALUES (%s, 'email_sent', 1)", (org,))
        assert w_controlling.collect_round(force=True) == 0              # je Organisation höchstens 1×/Stunde
        assert _q(su, org, m, "emails_sent_regular") == (4, "ledger")
        su.execute("UPDATE ccm.ctl_org_months SET computed_at = now() - interval '2 hours' WHERE org_id = %s", (org,))
        assert w_controlling.collect_round(force=True) >= 1
        assert _q(su, org, m, "emails_sent_regular") == (5, "ledger")
    finally:
        db._pool = old
        pool.close()
    # Worker darf nur die Runde, nicht die Betreiberfunktionen
    with _worker() as w, pytest.raises(psycopg.errors.InsufficientPrivilege):
        w.execute("SELECT ccm.admin_ctl_read(%s, 'report', '{}'::jsonb, NULL)", (b"x",))


# ------------------------------------------------------------------ Kosten- und Ergebnisrechnung
def _report_setup(su, adm):
    """Monat 2021-03 (31 Tage): A und B mit erfasstem Verbrauch, Preisen in EUR/USD/VND, Preiswechseln am 17.03."""
    a, b = _org(su, "rpa"), _org(su, "rpb")
    M = "2021-03"
    for o in (a, b):
        _om(su, o["org"], M)
    _um(su, a["org"], M, "storage_total_bytes", 3_000_000_000, source="db")
    _um(su, a["org"], M, "emails_sent_regular", 2000)
    _um(su, a["org"], M, "emails_sent_marketing", 1000)
    _um(su, a["org"], M, "emails_received", 2000)
    _um(su, a["org"], M, "ai_tokens_in", 1_000_000, source="ai_usage")
    _um(su, a["org"], M, "ai_tokens_out", 500_000, source="ai_usage")
    _um(su, b["org"], M, "storage_total_bytes", 1_000_000_000, source="db")
    _um(su, b["org"], M, "emails_sent_regular", 1000)
    # Einkauf (Speicher: Preiswechsel mitten im Monat; über API angelegt, Rest direkt)
    r = adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "storage_gb_month", "currency": "EUR",
                                           "unit_price_micros": 20000, "valid_from": "2021-01-01"})
    assert r.status_code == 201, r.text
    assert adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "storage_gb_month", "currency": "EUR",
                                              "unit_price_micros": 40000, "valid_from": "2021-03-17"}).status_code == 201
    _cost(su, "mail_regular_1000", "USD", 1_000_000, "2021-01-01")                 # Marketing ohne eigenen Preis -> regulär
    _cost(su, "mail_received_1000", "VND", 25_000_000_000, "2021-01-01")
    _cost(su, "ai_tokens_in_1m", "EUR", 3_000_000, "2021-01-01", dim="claude-sonnet-5-5")
    _cost(su, "ai_tokens_out_1m", "EUR", 15_000_000, "2021-01-01", dim="claude-sonnet-5-5")
    assert adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "infrastructure_month", "dimension": "hetzner",
                                              "currency": "EUR", "unit_price_micros": 10_000_000, "allocation": "storage",
                                              "label": "Server", "valid_from": "2021-01-01"}).status_code == 201
    _cost(su, "other_month", "EUR", 1_010_000, "2021-01-01", dim="support", allocation="equal")
    assert adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "payment", "currency": "EUR",
                                              "unit_price_micros": 250_000, "percent_bp": 250, "valid_from": "2021-01-01"}).status_code == 201
    # Kurse: EUR->USD 1,25 (USD->EUR über den Kehrwert), EUR->VND 27000
    assert adm.post(P + "/fx-rates", json={"reason": REASON, "base": "EUR", "quote": "USD", "rate": "1.25",
                                           "valid_from": "2021-01-01"}).status_code == 201
    _fx(su, "EUR", "VND", "27000", "2021-01-01")
    # Verkauf: Tarif pilot 50,00 € ab Januar, 62,00 € ab 17.03. (nicht freigegeben -> kalkulatorisch); B: Vereinbarung 0 €
    for amount, vf in ((5000, "2021-01-01"), (6200, "2021-03-17")):
        r = adm.post(P + "/sales/plans/pilot/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                             "amount_minor": amount, "valid_from": vf})
        assert r.status_code == 201, r.text
    r = adm.post(P + "/sales/agreements", json={"reason": REASON, "org_id": b["org"], "plan_id": "pilot", "currency": "EUR",
                                                 "billing_interval": "month", "amount_minor": 0, "valid_from": "2021-03-01",
                                                 "note": "Pilot kostenlos"})
    assert r.status_code == 201, r.text
    # tatsächliche Kosten
    inv = adm.post(P + "/provider-invoices", json={"reason": REASON, "provider": "Hetzner", "reference": "R-1",
                                                   "period_start": "2021-03-01", "period_end": "2021-03-31", "amount_minor": 1200,
                                                   "currency": "EUR", "cost_type": "infrastructure_month", "allocation": "storage"})
    assert inv.status_code == 201, inv.text
    assert adm.post(P + "/provider-invoices", json={"reason": REASON, "provider": "Resend", "period_start": "2021-02-15",
                                                    "period_end": "2021-03-16", "amount_minor": 150, "currency": "EUR",
                                                    "cost_type": "mail_regular_1000", "allocation": "direct",
                                                    "org_id": a["org"]}).status_code == 201
    void = adm.post(P + "/provider-invoices", json={"reason": REASON, "provider": "Irrtum", "period_start": "2021-03-01",
                                                    "period_end": "2021-03-31", "amount_minor": 99999, "currency": "EUR",
                                                    "cost_type": "other_month", "allocation": "equal"}).json()
    r = adm.post(f"{P}/provider-invoices/{void['invoice_id']}/void", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["voided"] is True
    assert adm.post(f"{P}/provider-invoices/{void['invoice_id']}/void", json={"reason": REASON}).json()["error"] == "invalid_state"
    return a, b, M, r.json()


def test_report_prices_fx_rounding_allocation_margin(su, opc):
    adm = opc()
    a, b, M, _ = _report_setup(su, adm)
    r = adm.get(P + "/report", params={"month": M})
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["report_currency"] == "EUR" and rep["minor_units"] == 2 and rep["days"] == 31 and rep["running"] is False
    assert rep["warnings"] == [] and rep["unallocated"] == {"estimated_minor": 0, "actual_minor": 0}
    orgs = {o["org_id"]: o for o in rep["orgs"]}
    assert set(orgs) == {a["org"], b["org"]}
    ca = {(c["cost_type"], c["dimension"]): c for c in orgs[a["org"]]["costs"]}
    est = {k: v["estimated_minor"] for k, v in ca.items()}
    # Speicher 3 GB: (16 Tage × 0,02 € + 15 Tage × 0,04 €) / 31 je GB = 8,90 ct -> 9
    assert est[("storage_gb_month", "")] == 9
    # 2000 Mails × 1 USD/1000 × 0,8 = 1,60 €; Marketing ohne eigenen Preis zum regulären Preis 0,80 €
    assert est[("mail_regular_1000", "")] == 160 and est[("mail_marketing_1000", "")] == 80
    # Empfang 2000 × 25 000 VND/1000 / 27 000 = 1,85 €
    assert est[("mail_received_1000", "")] == 185
    # KI-Standardmodell (Einstellung) claude-sonnet-5-5
    assert est[("ai_tokens_in_1m", "claude-sonnet-5-5")] == 300 and est[("ai_tokens_out_1m", "claude-sonnet-5-5")] == 750
    # Umlage: Infrastruktur nach Speicheranteil 3:1, Sonstiges gleichmäßig 1,01 € / 2 = 50,5 ct -> 51 (kaufmännisch)
    assert est[("infrastructure_month", "hetzner")] == 750 and est[("other_month", "support")] == 51
    # Zahlung: 2,5 % von 55,81 € + 0,25 € = 1,65 €
    assert est[("payment", "")] == 165
    oa, ob = orgs[a["org"]], orgs[b["org"]]
    # Umsatz tagesanteilig: (5000 × 16 + 6200 × 15) / 31 = 5580,6 -> 5581, kalkulatorisch (nicht freigegeben)
    assert oa["revenue_minor"] == 5581 and oa["revenue_status"] == "calculated" and oa["revenue_sources"] == ["plan"]
    assert oa["estimated_cost_minor"] == 2450 and oa["contribution_minor"] == 3131 and oa["margin_bp"] == 5610
    # Pilot B kostenlos, Kosten trotzdem erfasst
    assert ob["revenue_minor"] == 0 and ob["revenue_status"] == "calculated" and ob["revenue_sources"] == ["agreement"]
    assert ob["estimated_cost_minor"] == 384 and ob["contribution_minor"] == -384 and ob["margin_bp"] is None
    # geschätzt vs. tatsächlich (stornierte Rechnung zählt nicht; Teilzeitraum tagesanteilig 150 × 16/30 = 80)
    assert ca[("infrastructure_month", "")]["actual_minor"] == 900 and ca[("mail_regular_1000", "")]["actual_minor"] == 80
    assert oa["actual_cost_minor"] == 980 and oa["deviation_minor"] == 980 - 2450
    assert ob["actual_cost_minor"] == 300 and ob["deviation_minor"] == -84
    ct = {c["cost_type"]: c for c in rep["cost_types"]}
    assert ct["infrastructure_month"] == {"cost_type": "infrastructure_month", "estimated_minor": 1000, "actual_minor": 1200,
                                          "deviation_minor": 200}
    assert ct["other_month"]["estimated_minor"] == 102              # Summe gerundeter Zeilen (Rundungsdifferenz bleibt sichtbar)
    assert rep["totals"]["revenue_minor"] == 5581 and rep["totals"]["estimated_cost_minor"] == 2834
    assert rep["totals"]["calculated"] is True
    assert rep["plans"] == [{"plan_id": "pilot", "orgs": 2, "revenue_minor": 5581, "estimated_cost_minor": 2834,
                             "contribution_minor": 2747, "margin_bp": 4922, "actual_cost_minor": 1280, "calculated": True}]
    invs = adm.get(P + "/provider-invoices", params={"month": M}).json()["items"]
    assert len(invs) == 3 and sum(1 for x in invs if x["voided"]) == 1
    assert [x["provider"] for x in adm.get(P + "/provider-invoices", params={"org_id": a["org"]}).json()["items"]] == ["Resend"]
    # Filter auf eine Organisation
    one = adm.get(P + "/report", params={"month": M, "org_id": b["org"]}).json()
    assert [o["org_id"] for o in one["orgs"]] == [b["org"]] and one["orgs"][0]["estimated_cost_minor"] == 384

    # Freigabe der Vereinbarung -> B nicht mehr kalkulatorisch
    ag = adm.get(P + "/sales/agreements", params={"org_id": b["org"]}).json()["items"][0]
    r = adm.post(f"{P}/sales/prices/agreement/{ag['agreement_id']}/release",
                 json={"reason": REASON, "confirm": f"RELEASE {ag['agreement_id']}"})
    assert r.status_code == 200 and r.json()["released"] is True
    rep = adm.get(P + "/report", params={"month": M}).json()
    assert {o["org_id"]: o["revenue_status"] for o in rep["orgs"]}[b["org"]] == "released"

    # Berichtswährung USD (neue Version der Einstellung): Speicher 9 ct € -> 89 032 µ€ × 1,25 = 11 ct $, Versand 3 $
    r = adm.put(P + "/config/report_currency", json={"reason": REASON, "value": "USD"})
    assert r.status_code == 200 and r.json()["value"] == "USD"
    rep = adm.get(P + "/report", params={"month": M}).json()
    assert rep["report_currency"] == "USD"
    ca = {(c["cost_type"], c["dimension"]): c["estimated_minor"] for c in
          next(o for o in rep["orgs"] if o["org_id"] == a["org"])["costs"]}
    assert ca[("storage_gb_month", "")] == 11 and ca[("mail_regular_1000", "")] == 200 and ca[("mail_marketing_1000", "")] == 100
    # fehlender Kurs wird gemeldet, nicht geschätzt
    assert adm.put(P + "/config/report_currency", json={"reason": REASON, "value": "JPY"}).status_code == 200
    rep = adm.get(P + "/report", params={"month": M}).json()
    assert {"code": "fx_missing", "currency": "EUR"} in rep["warnings"] and rep["minor_units"] == 0
    assert adm.put(P + "/config/report_currency", json={"reason": REASON, "value": "EUR"}).status_code == 200


def test_report_csv_no_formula_injection(su, opc):
    adm = opc()
    a, b, M, _ = _report_setup(su, adm)
    su.execute("UPDATE ccm.orgs SET display_name = '=HYPERLINK(1)' WHERE org_id = %s", (a["org"],))
    r = adm.get(P + "/report.csv", params={"month": M})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    text = r.content.decode("utf-8")
    assert text.startswith("﻿")
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    assert rows[0][:3] == ["month", "currency", "org_id"]
    a_rows = [x for x in rows[1:] if x[2] == a["org"]]
    assert a_rows and all(x[3] == "'=HYPERLINK(1)" for x in a_rows)
    b_sum = next(x for x in rows[1:] if x[2] == b["org"] and x[12] == "")
    assert b_sum[8] == "-384"                                     # negative Zahlen bleiben Zahlen
    assert adm.get(P + "/report.csv", params={"month": "x"}).status_code == 422


def test_year_price_region_addon_and_released_revenue(su, opc):
    adm = opc()
    g = _org(su, "rpg")
    plan, addon, M = f"ctl-{uuid.uuid4().hex[:6]}", f"ctl-{uuid.uuid4().hex[:6]}", "2021-06"
    su.execute("INSERT INTO ccm.plans(plan_id, name, monthly_cap) VALUES (%s, 'Controlling-Test', 1000)", (plan,))
    su.execute("INSERT INTO ccm.addons(addon_id, name) VALUES (%s, '{\"en\": \"Extra\"}')", (addon,))
    _om(su, g["org"], M, plan, [addon])
    r = adm.put(f"{P}/sales/plans/{plan}", json={"reason": REASON, "visibility": "public", "bookable": False})
    assert r.status_code == 200 and r.json() == {"plan_id": plan, "visibility": "public", "bookable": False}
    assert adm.put(f"{P}/sales/addons/{addon}", json={"reason": REASON, "visibility": "individual"}).json()["visibility"] == "individual"
    ids = []
    for body in ({"currency": "EUR", "billing_interval": "year", "amount_minor": 12000, "valid_from": "2021-01-01"},
                 {"currency": "EUR", "region": "DE", "billing_interval": "month", "amount_minor": 1500, "valid_from": "2021-01-01"}):
        r = adm.post(f"{P}/sales/plans/{plan}/prices", json={"reason": REASON, **body})
        assert r.status_code == 201, r.text
        ids.append(("plan", r.json()["price_id"]))
    r = adm.post(f"{P}/sales/addons/{addon}/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                          "amount_minor": 300, "valid_from": "2021-01-01"})
    assert r.status_code == 201 and r.json()["addon_id"] == addon
    ids.append(("addon", r.json()["price_id"]))
    for kind, pid in ids:
        assert adm.post(f"{P}/sales/prices/{kind}/{pid}/release", json={"reason": REASON, "confirm": f"RELEASE {pid}"}).status_code == 200
    # ohne Region: Jahrespreis / 12 = 1000 + Zusatzpaket 300
    o = adm.get(P + "/report", params={"month": M}).json()["orgs"][0]
    assert (o["revenue_minor"], o["revenue_status"], o["revenue_sources"]) == (1300, "released", ["plan", "addon"])
    # Preisprofil Region DE -> regionale Monatsversion
    r = adm.put(f"{P}/orgs/{g['org']}/pricing", json={"reason": REASON, "region": "DE", "currency": None})
    assert r.status_code == 200 and r.json()["region"] == "DE"
    assert adm.get(P + "/report", params={"month": M}).json()["orgs"][0]["revenue_minor"] == 1800
    s = adm.get(P + "/sales").json()
    p = next(x for x in s["plans"] if x["plan_id"] == plan)
    assert p["visibility"] == "public" and p["bookable"] is False and len(p["prices"]) == 2 and p["included"]["monthly_cap"] == 1000
    assert next(x for x in s["addons"] if x["addon_id"] == addon)["prices"][0]["released"] is True
    assert adm.get(P + "/sales/agreements").json()["pricing"][0]["org_id"] == g["org"]
    # Fehlerfälle
    assert adm.put(f"{P}/sales/plans/nicht-da", json={"reason": REASON, "visibility": "public"}).status_code == 404
    assert adm.post(f"{P}/sales/addons/nicht-da/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                               "amount_minor": 1, "valid_from": "2021-01-01"}).status_code == 404
    assert adm.put(f"{P}/orgs/nicht-da/pricing", json={"reason": REASON, "region": "*"}).status_code == 404
    assert adm.put(f"{P}/orgs/{g['org']}/pricing", json={"reason": REASON, "region": "Deutschland"}).status_code == 422


def test_versioned_data_append_only_and_validation(su, opc):
    adm = opc()
    r = adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "payment", "currency": "EUR", "unit_price_micros": 1,
                                           "valid_from": "2026-01-01"})
    assert r.status_code == 422 and r.json()["details"]["fields"]["percent_bp"] == "required"
    r = adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "storage_gb_month", "currency": "EUR",
                                           "unit_price_micros": 1.5, "valid_from": "2026-01-01", "x": 1})
    assert r.status_code == 422 and r.json()["details"]["fields"] == {"x": "unknown"}
    r = adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "storage_gb_month", "currency": "EUR",
                                           "unit_price_micros": 1.5, "valid_from": "2026-01-01"})
    assert r.status_code == 422 and r.json()["details"]["fields"] == {"unit_price_micros": "invalid"}   # kein Gleitkomma
    assert adm.post(P + "/cost-prices", json={"cost_type": "storage_gb_month"}).json()["details"]["fields"] == {"reason": "required"}
    assert adm.post(P + "/fx-rates", json={"reason": REASON, "base": "EUR", "quote": "EUR", "rate": "1",
                                           "valid_from": "2026-01-01"}).status_code == 422
    assert adm.post(P + "/fx-rates", json={"reason": REASON, "base": "EUR", "quote": "USD", "rate": "0",
                                           "valid_from": "2026-01-01"}).status_code == 422
    for i, vf in enumerate(("2026-01-01", "2026-02-01")):
        assert adm.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "domain_month", "currency": "EUR",
                                                  "unit_price_micros": 1000 + i, "valid_from": vf}).status_code == 201
    items = adm.get(P + "/cost-prices", params={"cost_type": "domain_month"}).json()["items"]
    assert [x["unit_price_micros"] for x in items] == [1001, 1000] and [x["current"] for x in items] == [True, False]
    assert adm.get(P + "/fx-rates").json()["items"] == []
    with pytest.raises(psycopg.errors.RaiseException, match="append_only"):
        su.execute("UPDATE ccm.cost_prices SET unit_price_micros = 1 WHERE cost_type = 'domain_month'")
    with pytest.raises(psycopg.errors.RaiseException, match="append_only"):
        su.execute("DELETE FROM ccm.cost_prices WHERE cost_type = 'domain_month'")
    # Einstellungen: versioniert, Schwellen werden zusammengeführt
    r = adm.put(P + "/config/threshold_quota", json={"reason": REASON, "value": {"warn_bp": 5000}})
    assert r.status_code == 200 and r.json()["value"] == {"warn_bp": 5000}
    r = adm.put(P + "/config/threshold_increase", json={"reason": REASON, "value": {"factor_bp": 20000}, "valid_from": "2020-01-01"})
    assert r.status_code == 200 and r.json()["value"]["factor_bp"] == 20000 and r.json()["value"]["window_days"] == 7
    cfg = adm.get(P + "/config").json()
    assert cfg["effective"]["threshold_quota"] == {"warn_bp": 5000} and cfg["effective"]["report_currency"] == "EUR"
    assert len(cfg["history"]) == 2
    assert adm.put(P + "/config/threshold_quota", json={"reason": REASON, "value": {"warn_bp": 0}}).status_code == 422
    assert adm.put(P + "/config/threshold_quota", json={"reason": REASON, "value": {"other": 1}}).status_code == 422
    assert adm.put(P + "/config/report_currency", json={"reason": REASON, "value": "XXX"}).status_code == 422
    assert adm.put(P + "/config/whatever", json={"reason": REASON, "value": 1}).status_code == 404
    # Protokoll: Art, Version, Grund – ohne Beträge
    a = su.execute("""SELECT details FROM ccm.audit WHERE action = 'admin.controlling.cost_price' ORDER BY id DESC LIMIT 1""").fetchone()
    assert a["details"]["reason"] == REASON and a["details"]["cost_type"] == "domain_month" and "unit_price_micros" not in a["details"]
    assert su.execute("SELECT count(*) AS n FROM ccm.audit WHERE action = 'admin.view.controlling.cost_prices'").fetchone()["n"] >= 1


# ------------------------------------------------------------------ Warnungen
def test_alerts_unprofitable_increase_quota_idempotent(su, opc):
    adm = opc()
    a, b, M, _ = _report_setup(su, adm)
    today = datetime.now(timezone.utc).date()
    # unwirtschaftlich (abgeschlossener Monat): B (Pilot, 0 €) ja, A nein; zweite Prüfung legt nichts neu an
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s, %s) AS n", (b["org"], today, M + "-01")).fetchone()["n"] == 1
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s, %s) AS n", (b["org"], today, M + "-01")).fetchone()["n"] == 0
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s, %s) AS n", (a["org"], today, M + "-01")).fetchone()["n"] == 0
    al = su.execute("SELECT * FROM ccm.ctl_alerts WHERE org_id = %s", (b["org"],)).fetchall()
    assert len(al) == 1 and al[0]["kind"] == "unprofitable" and al[0]["count"] == 2 and al[0]["period"] == M
    assert al[0]["details"]["contribution_minor"] == -384
    assert su.execute("SELECT count(*) AS n FROM ccm.ops_events WHERE component = 'controlling' AND code = 'alert_unprofitable' "
                      "AND org_id = %s", (b["org"],)).fetchone()["n"] == 1

    # Kontingent: Monatsgrenze 10, 9 reserviert (90 % >= 80 %)
    c = _org(su, "alq")
    su.execute("UPDATE ccm.org_limits SET monthly_cap_override = 10 WHERE org_id = %s", (c["org"],))
    su.execute("INSERT INTO ccm.usage_ledger(org_id, kind, quantity) VALUES (%s, 'email_reserved', 9)", (c["org"],))
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s) AS n", (c["org"], today)).fetchone()["n"] == 1
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s) AS n", (c["org"], today)).fetchone()["n"] == 0
    q = su.execute("SELECT * FROM ccm.ctl_alerts WHERE org_id = %s", (c["org"],)).fetchall()
    assert [(x["kind"], x["metric"], x["details"]["ratio_bp"], x["details"]["exhausted"]) for x in q] == \
        [("quota", "emails_month", 9000, False)]

    # ungewöhnlicher Anstieg: 7 Vortage je 100, heute 1000 (> 3-fach)
    d = _org(su, "ali")
    for i in range(1, 8):
        su.execute("INSERT INTO ccm.usage_daily(org_id, day, metric, quantity, mtd, source) VALUES (%s,%s,'emails_sent_regular',100,0,'ledger')",
                   (d["org"], today - timedelta(days=i)))
    su.execute("INSERT INTO ccm.usage_daily(org_id, day, metric, quantity, mtd, source) VALUES (%s,%s,'emails_sent_regular',1000,0,'ledger')",
               (d["org"], today))
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s) AS n", (d["org"], today)).fetchone()["n"] == 1
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s) AS n", (d["org"], today)).fetchone()["n"] == 0
    inc = su.execute("SELECT * FROM ccm.ctl_alerts WHERE org_id = %s", (d["org"],)).fetchone()
    assert inc["kind"] == "increase" and inc["metric"] == "emails_sent_regular" and inc["details"]["average"] == 100

    # Betreiber: lesen, bestätigen, schließen (geschlossen = für diesen Zeitraum nicht erneut)
    items = adm.get(P + "/alerts").json()["items"]
    assert {x["kind"] for x in items if x["org_id"] in (b["org"], c["org"], d["org"])} == {"unprofitable", "quota", "increase"}
    ro = opc("operator_readonly")
    ro_items = ro.get(P + "/alerts", params={"status": "all"}).json()["items"]
    assert all(x["kind"] != "unprofitable" for x in ro_items) and any(x["org_id"] == c["org"] for x in ro_items)
    assert ro.get(P + "/alerts", params={"status": "bad"}).status_code == 422
    unp = next(x for x in items if x["org_id"] == b["org"])
    assert ro.post(f"{P}/alerts/{unp['alert_id']}/acknowledge", json={"reason": REASON}).json()["error"] == "forbidden"
    r = adm.post(f"{P}/alerts/{unp['alert_id']}/acknowledge", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["status"] == "acknowledged"
    assert adm.post(f"{P}/alerts/{unp['alert_id']}/acknowledge", json={"reason": REASON}).json()["error"] == "invalid_state"
    r = adm.post(f"{P}/alerts/{unp['alert_id']}/close", json={"reason": REASON})
    assert r.status_code == 200 and r.json()["status"] == "closed"
    assert adm.post(f"{P}/alerts/{unp['alert_id']}/close", json={"reason": REASON}).status_code == 409
    assert su.execute("SELECT ccm.ctl_alerts_eval(%s, %s, %s) AS n", (b["org"], today, M + "-01")).fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.ctl_alerts WHERE org_id = %s", (b["org"],)).fetchone()["n"] == 1
    assert adm.get(P + "/alerts", params={"kind": "unprofitable", "org_id": b["org"]}).json()["items"] == []
    assert len(adm.get(P + "/alerts", params={"status": "closed", "org_id": b["org"]}).json()["items"]) == 1
    assert adm.post(f"{P}/alerts/{uuid.uuid4()}/close", json={"reason": REASON}).status_code == 404
    assert adm.post(f"{P}/alerts/kein-uuid/close", json={"reason": REASON}).status_code == 404
    # keine automatische Sperre
    assert su.execute("SELECT status, sending_mode FROM ccm.orgs WHERE org_id = %s", (c["org"],)).fetchone() == \
        {"status": "active", "sending_mode": "internal_only"}


# ------------------------------------------------------------------ Rechte
def test_rights_tenant_404_no_mfa_403_support_no_costs(su, orgs, api, opc):
    a, _ = orgs
    tenant = api(a, "owner")
    for path in ("/usage", "/report", "/report.csv", "/cost-prices", "/fx-rates", "/config", "/sales", "/sales/agreements",
                 "/provider-invoices", "/alerts", "/currencies", f"/usage/{a['org']}"):
        r = tenant.get(P + path)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, path
    assert tenant.post(P + "/cost-prices", json={"reason": REASON}).status_code == 404
    nomfa = opc("operator_admin", mfa=False)
    assert nomfa.get(P + "/usage").json() == {"error": "mfa_required"}
    assert nomfa.get(P + "/report").status_code == 403
    for role in ("operator_support", "operator_readonly"):
        c = opc(role)
        assert c.get(P + "/usage").status_code == 200
        cur = c.get(P + "/currencies").json()
        assert cur["report_currency"] == "EUR" and {"code": "VND", "minor_units": 0} in cur["items"]
        for path in ("/report", "/report.csv", "/cost-prices", "/fx-rates", "/config", "/sales", "/sales/agreements",
                     "/provider-invoices"):
            r = c.get(P + path)
            assert r.status_code == 403 and r.json()["error"] == "forbidden", (role, path)
        r = c.post(P + "/cost-prices", json={"reason": REASON, "cost_type": "storage_gb_month", "currency": "EUR",
                                             "unit_price_micros": 1, "valid_from": "2026-01-01"})
        assert r.status_code == 403 and r.json()["error"] == "forbidden"
        assert c.post(P + "/collect", json={"reason": REASON, "org_id": a["org"]}).status_code == 403
    # Datenbank: ccm_app kommt nicht an die Tabellen; Betreiberfunktion ohne Betreiber -> not_found
    with psycopg.connect(_dsn("ccm_app"), autocommit=True) as app_c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_c.execute("SELECT * FROM ccm.cost_prices")
        with pytest.raises(psycopg.errors.RaiseException, match="not_found"):
            app_c.execute("SELECT ccm.admin_ctl_read(%s, 'usage', '{}'::jsonb, NULL)", (b"\x00" * 32,))


# ------------------------------------------------------------------ Mandant: Preis erst nach Freigabe, keine Buchung
def test_tenant_sees_price_only_after_release_and_no_booking(su, api, opc):
    adm = opc()
    f = _org(su, "tnp")
    plan = f"ctl-{uuid.uuid4().hex[:6]}"
    su.execute("INSERT INTO ccm.plans(plan_id, name, monthly_cap) VALUES (%s, 'Preis-Test', 1000)", (plan,))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (plan, f["org"]))
    tenant = api(f, "owner")
    assert tenant.get("/api/org/plan").json()["price"] is None
    today = datetime.now(timezone.utc).date()
    yesterday, tomorrow = today - timedelta(days=1), today + timedelta(days=1)
    pid = adm.post(f"{P}/sales/plans/{plan}/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                           "amount_minor": 1990, "valid_from": yesterday.isoformat()}).json()["price_id"]
    assert tenant.get("/api/org/plan").json()["price"] is None                       # nicht freigegeben
    r = adm.post(f"{P}/sales/prices/plan/{pid}/release", json={"reason": REASON, "confirm": "RELEASE"})
    assert r.status_code == 409 and r.json() == {"error": "confirm_mismatch", "details": {"expected": f"RELEASE {pid}"}}
    assert adm.post(f"{P}/sales/prices/plan/{pid}/release", json={"reason": REASON, "confirm": f"RELEASE {pid}"}).status_code == 200
    assert adm.post(f"{P}/sales/prices/plan/{pid}/release",
                    json={"reason": REASON, "confirm": f"RELEASE {pid}"}).json()["error"] == "invalid_state"
    assert adm.post(f"{P}/sales/prices/plan/999999999/release", json={"reason": REASON, "confirm": "x"}).status_code == 404
    price = tenant.get("/api/org/plan").json()["price"]
    assert price == {"source": "plan", "amount_minor": 1990, "currency": "EUR", "minor_units": 2, "billing_interval": "month",
                     "valid_from": yesterday.isoformat()}
    # künftige Version (noch nicht gültig) ändert nichts; heute gültige, nicht freigegebene Version verbirgt den Preis
    adm.post(f"{P}/sales/plans/{plan}/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                     "amount_minor": 2990, "valid_from": tomorrow.isoformat()})
    assert tenant.get("/api/org/plan").json()["price"]["amount_minor"] == 1990
    adm.post(f"{P}/sales/plans/{plan}/prices", json={"reason": REASON, "currency": "EUR", "billing_interval": "month",
                                                     "amount_minor": 2490, "valid_from": today.isoformat()})
    assert tenant.get("/api/org/plan").json()["price"] is None
    # individuelle Vereinbarung geht vor, aber erst nach Freigabe
    ag = adm.post(P + "/sales/agreements", json={"reason": REASON, "org_id": f["org"], "currency": "VND", "billing_interval": "year",
                                                 "amount_minor": 1200000, "valid_from": yesterday.isoformat()}).json()
    assert tenant.get("/api/org/plan").json()["price"] is None
    adm.post(f"{P}/sales/prices/agreement/{ag['agreement_id']}/release",
             json={"reason": REASON, "confirm": f"RELEASE {ag['agreement_id']}"})
    assert tenant.get("/api/org/plan").json()["price"] == {"source": "agreement", "amount_minor": 1200000, "currency": "VND",
                                                          "minor_units": 0, "billing_interval": "year",
                                                          "valid_from": yesterday.isoformat()}
    r = adm.post(P + "/sales/agreements", json={"reason": REASON, "org_id": f["org"], "active": True, "valid_from": "2026-01-01"})
    assert r.status_code == 422 and set(r.json()["details"]["fields"]) == {"currency", "billing_interval", "amount_minor"}
    # keine Buchung: nie buchbar, auch nicht direkt in der Datenbank
    r = adm.put(f"{P}/sales/plans/{plan}", json={"reason": REASON, "visibility": "public", "bookable": True})
    assert r.status_code == 422 and r.json()["details"]["fields"] == {"bookable": "not_allowed"}
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE ccm.plans SET bookable = true WHERE plan_id = %s", (plan,))
    assert su.execute("SELECT count(*) AS n FROM ccm.plans WHERE bookable").fetchone()["n"] == 0
    assert su.execute("SELECT count(*) AS n FROM ccm.addons WHERE bookable").fetchone()["n"] == 0
    # Mandant sieht Preise nicht über die Betreiberpfade und nicht fremde Organisationen
    with psycopg.connect(_dsn("ccm_app"), autocommit=True) as app_c:
        app_c.execute("SELECT set_config('ccm.org_id', %s, false)", ("andere-org",))
        with pytest.raises(psycopg.errors.RaiseException, match="forbidden"):
            app_c.execute("SELECT ccm.org_plan_price(%s)", (f["org"],))


def test_sheslays_migration_creates_plan_and_free_agreement_without_reassigning(su):
    o = su.execute("SELECT plan_id FROM ccm.orgs WHERE org_id = 'sheslays'").fetchone()
    assert o["plan_id"] == "pilot"                                                     # Zuordnung unverändert
    p = su.execute("SELECT * FROM ccm.plans WHERE plan_id = 'sheslays-pilot'").fetchone()
    assert p["visibility"] == "individual" and p["bookable"] is False and p["active"] is True
    assert p["monthly_cap"] > 0 and p["name"].startswith("SheSlays")
    ag = su.execute("SELECT * FROM ccm.org_price_agreements WHERE org_id = 'sheslays'").fetchall()
    assert len(ag) == 1 and ag[0]["amount_minor"] == 0 and ag[0]["released_at"] is None and ag[0]["plan_id"] == "sheslays-pilot"
