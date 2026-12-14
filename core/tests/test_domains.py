"""Strang Domains/Postfächer: Domain-Anspruch (Blockliste, Eindeutigkeit, Subdomains fremder Domains), DNS-Auswertung je Eintrag,
Eigentumsbestätigung, Postfächer/Aliasse/Verteiler/Weiterleitungen, Speicher-Kontingent, Freigabe externer Weiterleitung,
Mandantentrennung, Rollen, Reconciler gegen Mailcow (Idempotenz, Fehler/Backoff, Löschen nach Schonfrist), App-Passwörter.

ALLE Mailcow- und DNS-Aufrufe sind gemockt (httpx.MockTransport mit einem Fake-Mailcow im Speicher, Fake-Resolver).
Diese Tests belegen NICHT, dass die echte Mailcow-API so antwortet – die Endpunkte sind gegen die gepinnte Version zu prüfen."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager

import httpx
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, connect

KEY = "test-mailcow-key-5f1c0d2e"
HOST = "mx1.mail.test"
SPF_INC = "spf.mail.test"
DKIM = "v=DKIM1;k=rsa;t=s;s=email;p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAfake"
MIB = 1048576


# ===================================================================================================== Hilfen
class FakeResolver:
    def __init__(self, txt=None, mx=None, cname=None):
        self.t, self.m, self.c = dict(txt or {}), dict(mx or {}), dict(cname or {})

    def _get(self, store, name):
        from ccm import dnscheck
        v = store.get(name.lower(), [])
        if v == "TIMEOUT":
            raise dnscheck.DNSError("timeout")
        return list(v)

    def txt(self, name):
        return self._get(self.t, name)

    def mx(self, name):
        return self._get(self.m, name)

    def cname(self, name):
        return self._get(self.c, name)


class FakeMailcow:
    """Mailcow-API im Speicher (Annahmen wie in core/ccm/mailcow.py dokumentiert)."""

    def __init__(self, fail=None):
        self.domains, self.dkim, self.mailboxes, self.aliases, self.app = {}, {}, {}, {}, {}
        self.next_id, self.calls, self.fail = 100, [], fail

    def ok(self):
        return httpx.Response(200, json=[{"type": "success", "log": [], "msg": ["ok"]}])

    def danger(self, code):
        return httpx.Response(200, json=[{"type": "danger", "log": [], "msg": [code]}])

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-API-Key") == KEY
        p = request.url.path
        assert p.startswith("/api/v1/")
        p = p[len("/api/v1"):]
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, p, body))
        if self.fail:
            r = self.fail(request.method, p, body)
            if r is not None:
                return r
        if request.method == "GET":
            parts = p.split("/")
            if p.startswith("/get/domain/"):
                return httpx.Response(200, json=self.domains.get(parts[-1], {}))
            if p.startswith("/get/dkim/"):
                return httpx.Response(200, json=self.dkim.get(parts[-1], {}))
            if p == "/get/mailbox/all":
                return httpx.Response(200, json=list(self.mailboxes.values()))
            if p.startswith("/get/mailbox/"):
                return httpx.Response(200, json=self.mailboxes.get(parts[-1], {}))
            if p == "/get/alias/all":
                return httpx.Response(200, json=list(self.aliases.values()))
            if p.startswith("/get/alias/"):
                return httpx.Response(200, json=self.aliases.get(int(parts[-1]), {}))
            if p.startswith("/get/app-passwd/all/"):
                return httpx.Response(200, json=[a for a in self.app.values() if a["mailbox"] == parts[-1]])
            return httpx.Response(404)
        if p == "/add/domain":
            if body["domain"] in self.domains:
                return self.danger("domain_exists")
            self.domains[body["domain"]] = dict(body)
            return self.ok()
        if p == "/edit/domain":
            for d in body["items"]:
                self.domains[d].update(body["attr"])
            return self.ok()
        if p == "/delete/domain":
            for d in body:
                if any(m.endswith("@" + d) for m in self.mailboxes):
                    return self.danger("domain_not_empty")
                self.domains.pop(d, None)
            return self.ok()
        if p == "/add/dkim":
            self.dkim[body["domains"]] = {"dkim_txt": DKIM, "dkim_selector": body["dkim_selector"], "length": "2048"}
            return self.ok()
        if p == "/delete/dkim":
            for d in body:
                self.dkim.pop(d, None)
            return self.ok()
        if p == "/add/mailbox":
            addr = f"{body['local_part']}@{body['domain']}"
            if body["domain"] not in self.domains:
                return self.danger("domain_not_found")
            if addr in self.mailboxes:
                return self.danger("object_exists")
            assert body["password"] == body["password2"] and len(body["password"]) >= 32
            self.mailboxes[addr] = {"username": addr, "name": body["name"], "quota": body["quota"], "active": body["active"],
                                    "quota_used": 4096}
            return self.ok()
        if p == "/edit/mailbox":
            for a in body["items"]:
                self.mailboxes[a].update(body["attr"])
            return self.ok()
        if p == "/delete/mailbox":
            for a in body:
                self.mailboxes.pop(a, None)
            return self.ok()
        if p == "/add/alias":
            if any(a["address"] == body["address"] for a in self.aliases.values()):
                return self.danger("alias_exists")
            self.next_id += 1
            self.aliases[self.next_id] = {"id": self.next_id, **body}
            return self.ok()
        if p == "/edit/alias":
            for i in body["items"]:
                self.aliases[int(i)].update(body["attr"])
            return self.ok()
        if p == "/delete/alias":
            for i in body:
                self.aliases.pop(int(i), None)
            return self.ok()
        if p == "/add/app-passwd":
            assert body["app_passwd"] == body["app_passwd2"]
            self.next_id += 1
            self.app[self.next_id] = {"id": self.next_id, "name": body["app_name"], "mailbox": body["username"],
                                      "protocols": body["protocols"]}
            return self.ok()
        if p == "/delete/app-passwd":
            for i in body:
                self.app.pop(int(i), None)
            return self.ok()
        return httpx.Response(404)

    def adds(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].startswith("/add/")]


@contextmanager
def as_worker_pool():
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


@pytest.fixture()
def fake_mc(monkeypatch):
    """Mailcow 'konfiguriert' – aber nur gegen den Fake im Speicher."""
    from ccm import mailcow
    fake = FakeMailcow()
    monkeypatch.setenv("MAILCOW_API_URL", "http://mailcow.internal.test")
    monkeypatch.setenv("MAILCOW_API_KEY", KEY)
    monkeypatch.setattr(mailcow, "TRANSPORT", httpx.MockTransport(fake.handler))
    return fake


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from ccm import app as A
    monkeypatch.delenv("MAILCOW_API_URL", raising=False)
    monkeypatch.delenv("MAILCOW_API_KEY", raising=False)
    monkeypatch.setenv("CCM_MAIL_HOST", HOST)
    monkeypatch.setenv("CCM_MAIL_SPF_INCLUDE", SPF_INC)
    A.LIMIT.hits.clear()


def dom_name(prefix: str = "d") -> str:
    return f"{prefix}{uuid.uuid4().hex[:10]}.vn"


def new_domain(c, name: str | None = None, purpose: str = "business") -> dict:
    r = c.post("/api/domains", json={"domain": name or dom_name(), "purpose": purpose})
    assert r.status_code == 201, r.text
    return r.json()


def verify(su, domain_id, synced: bool = False):
    su.execute("""UPDATE ccm.mail_domains SET status = 'verified', verified_at = now(), sync_state = %s,
                         mailcow_synced_at = CASE WHEN %s THEN now() END WHERE domain_id = %s""",
               ("synced" if synced else "pending_infrastructure", synced, domain_id))


def isolate(su, org: str):
    """Abgleich-Objekte anderer Tests aus dem Weg räumen (nur für die Worker-Runden dieses Tests)."""
    for t in ("mail_domains", "mailboxes", "mail_aliases", "mail_lists", "mail_app_passwords"):
        su.execute(f"UPDATE ccm.{t} SET next_attempt_at = now() + interval '1 day' WHERE org_id <> %s", (org,))


def add_member(su, org: str, role: str = "sender") -> uuid.UUID:
    uid = su.execute("""INSERT INTO ccm.users(identity_issuer, identity_subject, email_norm, display_name)
                        VALUES ('https://id.test', %s, %s, 'M') RETURNING user_id""",
                     (f"sub-{uuid.uuid4()}", f"m-{uuid.uuid4().hex[:6]}@{org}.test")).fetchone()["user_id"]
    su.execute("INSERT INTO ccm.memberships(org_id, user_id, role, granted_by) VALUES (%s,%s,%s,'test')", (org, uid, role))
    return uid


def mailbox(c, domain_id, lp: str, kind: str = "shared", owner=None, quota: int = 100 * MIB) -> dict:
    body = {"domain_id": domain_id, "local_part": lp, "kind": kind, "display_name": lp.title(), "quota_bytes": quota}
    if owner:
        body["owner_user_id"] = str(owner)
    r = c.post("/api/mail/mailboxes", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def rounds(n: int = 5) -> int:
    from ccm import w_domains
    total = 0
    with as_worker_pool():
        for _ in range(n):
            k = w_domains.sync_round(force=True)
            total += k
            if not k:
                break
    return total


# ===================================================================================================== DNS-Auswertung (rein)
CFG = {"mail_host": HOST, "spf_include": SPF_INC, "dmarc_rua": None, "tlsrpt_rua": None}


def test_spf_evaluation():
    from ccm.dnscheck import check_spf
    base = {SPF_INC: ["v=spf1 ip4:192.0.2.1 -all"]}
    rv = FakeResolver(txt={**base, "ex.vn": ["v=spf1 include:spf.mail.test ~all", "google-site-verification=x"]})
    r = check_spf("ex.vn", CFG, rv)
    assert (r["status"], r["code"], r["details"]["lookups"]) == ("ok", "spf_ok", 1)
    assert check_spf("none.vn", CFG, FakeResolver())["status"] == "missing"
    r = check_spf("two.vn", CFG, FakeResolver(txt={"two.vn": ["v=spf1 mx ~all", "v=spf1 include:spf.mail.test ~all"]}))
    assert (r["status"], r["code"]) == ("mismatch", "spf_multiple_records")
    r = check_spf("p.vn", CFG, FakeResolver(txt={"p.vn": ["v=spf1 include:spf.mail.test +all"]}))
    assert (r["status"], r["code"]) == ("mismatch", "spf_allow_all")
    r = check_spf("m.vn", CFG, FakeResolver(txt={"m.vn": ["v=spf1 include:_spf.other.test ~all"]}))
    assert (r["status"], r["code"]) == ("mismatch", "spf_include_missing")
    r = check_spf("d.vn", CFG, FakeResolver(txt={**base, "d.vn": ["v=spf1 include:spf.mail.test include:spf.mail.test ~all"]}))
    assert r["status"] == "warning" and "spf_duplicate_mechanism" in r["codes"]
    # mehr als 10 DNS-Abfragen (rekursiv über include)
    many = {f"i{i}.test": ["v=spf1 a mx ~all"] for i in range(5)}
    rec = "v=spf1 include:spf.mail.test " + " ".join(f"include:i{i}.test" for i in range(5)) + " ~all"
    r = check_spf("big.vn", CFG, FakeResolver(txt={**base, **many, "big.vn": [rec]}))
    assert (r["status"], r["code"]) == ("warning", "spf_too_many_lookups")
    assert r["details"]["lookups"] == 16
    # Schleifen in include brechen ab
    loop = {"l1.test": ["v=spf1 include:l2.test ~all"], "l2.test": ["v=spf1 include:l1.test ~all"]}
    r = check_spf("loop.vn", CFG, FakeResolver(txt={**base, **loop, "loop.vn": ["v=spf1 include:spf.mail.test include:l1.test ~all"]}))
    assert r["details"]["lookups"] == 4
    # ohne Betreiber-Include genügt "mx"
    r = check_spf("mx.vn", {**CFG, "spf_include": None}, FakeResolver(txt={"mx.vn": ["v=spf1 mx -all"]}))
    assert r["status"] == "ok"


def test_dkim_dmarc_mx_ownership_evaluation():
    from ccm.dnscheck import check_dkim, check_dmarc, check_mx, check_ownership, dmarc_parse
    name = "dkim._domainkey.ex.vn"
    ok = FakeResolver(txt={name: ["v=DKIM1; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOC AQ8AMIIBCgKCAQEAfake"]})
    assert check_dkim("ex.vn", "dkim", DKIM, ok)["status"] == "ok"
    assert check_dkim("ex.vn", "dkim", DKIM, FakeResolver())["code"] == "dkim_missing"
    assert check_dkim("ex.vn", "dkim", DKIM, FakeResolver(txt={name: ["v=DKIM1; k=rsa; p=OTHER"]}))["code"] == "dkim_key_mismatch"
    assert check_dkim("ex.vn", "dkim", DKIM, FakeResolver(txt={name: ["v=DKIM1; p="]}))["code"] == "dkim_revoked"
    r = check_dkim("ex.vn", "dkim", None, FakeResolver())
    assert (r["status"], r["code"]) == ("warning", "dkim_key_pending")

    assert dmarc_parse("v=DMARC1; p=quarantine; rua=mailto:d@ex.vn")["p"] == "quarantine"
    assert check_dmarc("ex.vn", FakeResolver())["status"] == "missing"
    r = check_dmarc("ex.vn", FakeResolver(txt={"_dmarc.ex.vn": ["v=DMARC1; p=none; rua=mailto:d@ex.vn"]}))
    assert (r["status"], r["code"], r["details"]["policy"]) == ("warning", "dmarc_policy_none", "none")
    r = check_dmarc("ex.vn", FakeResolver(txt={"_dmarc.ex.vn": ["v=DMARC1;p=reject"]}))
    assert (r["status"], r["details"]["policy"]) == ("ok", "reject")
    assert check_dmarc("ex.vn", FakeResolver(txt={"_dmarc.ex.vn": ["v=DMARC1; p=bogus"]}))["code"] == "dmarc_invalid"
    assert check_dmarc("ex.vn", FakeResolver(txt={"_dmarc.ex.vn": ["v=DMARC1; p=none", "v=DMARC1; p=reject"]}))["code"] \
        == "dmarc_multiple_records"

    assert check_mx("ex.vn", HOST, FakeResolver(mx={"ex.vn": [(10, HOST)]}))["status"] == "ok"
    assert check_mx("ex.vn", HOST, FakeResolver(mx={"ex.vn": [(10, "mx.other.test")]}))["code"] == "mx_wrong_host"
    assert check_mx("ex.vn", HOST, FakeResolver(mx={"ex.vn": [(10, HOST), (20, "b.test")]}))["code"] == "mx_foreign_hosts"
    assert check_mx("ex.vn", HOST, FakeResolver())["code"] == "mx_missing"
    assert check_mx("ex.vn", None, FakeResolver())["code"] == "mail_host_pending"

    tok = "a" * 32
    assert check_ownership("ex.vn", tok, FakeResolver(txt={"_ryhcc-verify.ex.vn": [f"ryhcc-verify={tok}"]}))["status"] == "ok"
    assert check_ownership("ex.vn", tok, FakeResolver(txt={"_ryhcc-verify.ex.vn": ["ryhcc-verify=x"]}))["code"] \
        == "ownership_token_mismatch"
    assert check_ownership("ex.vn", tok, FakeResolver())["code"] == "ownership_missing"


def test_evaluate_ready_and_dns_errors():
    from ccm.dnscheck import evaluate, expected_records
    tok = "b" * 32
    d = {"domain": "ex.vn", "purpose": "business", "verify_token": tok, "dkim_selector": "dkim", "dkim_txt": DKIM,
         "dmarc_policy": "quarantine", "dmarc_rua": None, "mta_sts": False, "tls_rpt": False, "marketing_records": []}
    exp = {r["key"]: r for r in expected_records(d, CFG)}
    assert set(exp) == {"ownership", "mx", "spf", "dkim", "dmarc", "autodiscover", "autoconfig"}
    assert exp["mx"]["value"] == HOST and exp["spf"]["value"] == f"v=spf1 include:{SPF_INC} ~all"
    assert exp["dkim"]["name"] == "dkim._domainkey.ex.vn" and exp["dmarc"]["value"].startswith("v=DMARC1; p=quarantine")
    good = FakeResolver(
        txt={"_ryhcc-verify.ex.vn": [f"ryhcc-verify={tok}"], "ex.vn": [f"v=spf1 include:{SPF_INC} ~all"],
             SPF_INC: ["v=spf1 ip4:192.0.2.1 -all"], "dkim._domainkey.ex.vn": [DKIM], "_dmarc.ex.vn": ["v=DMARC1; p=quarantine"]},
        mx={"ex.vn": [(10, HOST)]}, cname={"autodiscover.ex.vn": [HOST], "autoconfig.ex.vn": [HOST]})
    res = evaluate(d, CFG, good)
    assert (res["overall"], res["ready"]) == ("ok", True)
    bad = FakeResolver(txt={**good.t, "ex.vn": "TIMEOUT"}, mx=good.m, cname=good.c)
    res = evaluate(d, CFG, bad)
    spf = next(r for r in res["results"] if r["key"] == "spf")
    assert (spf["status"], spf["code"]) == ("warning", "dns_error") and res["ready"] is False
    # Marketing: nur Eigentum + vom Betreiber hinterlegte Einträge
    m = {**d, "purpose": "marketing", "marketing_records": [{"type": "TXT", "name": "send.ex.vn", "value": "v=spf1 include:x ~all"}]}
    keys = [r["key"] for r in expected_records(m, CFG)]
    assert keys == ["ownership", "marketing_0"]


# ===================================================================================================== Domain-Anspruch
def test_domain_claim_rules(api, orgs, su, monkeypatch):
    from ccm import dnscheck
    a, b = orgs
    ca, cb = api(a), api(b)
    for bad in ("gmail.com", "Mail.GMAIL.com.", "shop.example.com"):
        r = ca.post("/api/domains", json={"domain": bad})
        assert (r.status_code, r.json()["error"]) == (422, "domain_blocked"), bad
    for bad in ("not a domain", "http://x.vn", "a@b.vn", "x", "-x.vn"):
        assert ca.post("/api/domains", json={"domain": bad}).status_code == 422, bad
    assert ca.post("/api/domains", json={"domain": dom_name(), "purpose": "spam"}).status_code == 422
    name = dom_name()
    d = new_domain(ca, name.upper() + ".")
    assert (d["domain"], d["status"], d["purpose"], d["sync_state"]) == (name, "pending_dns", "business", "not_required")
    assert (ca.post("/api/domains", json={"domain": name}).json()["error"]) == "domain_exists"
    r = cb.post("/api/domains", json={"domain": name})
    assert (r.status_code, r.json()["error"]) == (409, "domain_taken")
    # Subdomain einer fremden, aber unbestätigten Domain: erlaubt; nach Bestätigung der Hauptdomain gesperrt
    sub_b = new_domain(cb, f"shop.{name}")
    verify(su, d["domain_id"])
    r = cb.post("/api/domains", json={"domain": f"x.{name}"})
    assert (r.status_code, r.json()["error"]) == (409, "domain_taken")
    fake = FakeResolver(txt={f"_ryhcc-verify.shop.{name}": [
        "ryhcc-verify=" + su.execute("SELECT verify_token FROM ccm.mail_domains WHERE domain_id = %s",
                                     (sub_b["domain_id"],)).fetchone()["verify_token"]]})
    monkeypatch.setattr(dnscheck, "resolver", lambda: fake)
    r = cb.post(f"/api/domains/{sub_b['domain_id']}/verify")
    assert (r.status_code, r.json()["error"]) == (409, "domain_taken")
    # Verwaister Anspruch einer anderen Organisation verfällt nach 14 Tagen
    stale = new_domain(cb)
    su.execute("UPDATE ccm.mail_domains SET created_at = now() - interval '15 days' WHERE domain_id = %s", (stale["domain_id"],))
    taken = new_domain(ca, stale["domain"])
    assert taken["domain_id"] != stale["domain_id"]
    assert cb.get(f"/api/domains/{stale['domain_id']}").status_code == 404
    # Marketing-Domain, IDN wird in Punycode gespeichert
    m = new_domain(ca, f"notify.{dom_name('m')}", "marketing")
    assert m["purpose"] == "marketing"
    idn = new_domain(ca, f"bücher{uuid.uuid4().hex[:6]}.vn")
    assert idn["domain"].startswith("xn--")
    # Aufräumen im Worker: unbestätigte Ansprüche > 14 Tage
    old = new_domain(ca)
    su.execute("UPDATE ccm.mail_domains SET created_at = now() - interval '20 days' WHERE domain_id = %s", (old["domain_id"],))
    from ccm import w_domains
    with as_worker_pool():
        w_domains.housekeeping_round(force=True)
    assert ca.get(f"/api/domains/{old['domain_id']}").status_code == 404


# ===================================================================================================== Bestätigung, DNS-Assistent
def test_verify_dns_wizard_and_pending_infrastructure(api, orgs, su, monkeypatch):
    from ccm import dnscheck, w_domains
    a, _ = orgs
    c = api(a)
    d = new_domain(c)
    did, name = d["domain_id"], d["domain"]
    # vor Eigentumsnachweis keine Postfächer
    r = c.post("/api/mail/mailboxes", json={"domain_id": did, "local_part": "info", "kind": "shared", "display_name": "Info"})
    assert (r.status_code, r.json()["error"]) == (409, "domain_not_verified")
    dns = c.get(f"/api/domains/{did}/dns").json()
    recs = {x["key"]: x for x in dns["records"]}
    assert dns["infrastructure_pending"] is True
    assert recs["ownership"]["name"] == f"_ryhcc-verify.{name}" and recs["ownership"]["value"].startswith("ryhcc-verify=")
    assert recs["mx"]["value"] == HOST and recs["dkim"]["pending"] is True and recs["dkim"]["value"] is None
    assert all(x["explain"].startswith("dns.explain.") for x in dns["records"])
    fake = FakeResolver()
    monkeypatch.setattr(dnscheck, "resolver", lambda: fake)
    r = c.post(f"/api/domains/{did}/verify").json()
    assert r["verified"] is False and r["ownership"]["code"] == "ownership_missing"
    fake.t[f"_ryhcc-verify.{name}"] = [recs["ownership"]["value"]]
    r = c.post(f"/api/domains/{did}/verify").json()
    assert r["verified"] is True and r["domain"]["status"] == "verified"
    assert r["domain"]["sync_state"] == "pending_infrastructure" and r["domain"]["infrastructure_pending"] is True
    # volle Prüfung: gespeichert, Status bleibt verified (Mailcow fehlt, DKIM fehlt)
    chk = c.post(f"/api/domains/{did}/check").json()
    assert chk["overall"] == "error" and chk["ready"] is False and chk["domain"]["status"] == "verified"
    by = {x["key"]: x for x in chk["results"]}
    assert by["ownership"]["status"] == "ok" and by["mx"]["status"] == "missing" and by["dkim"]["code"] == "dkim_key_pending"
    hist = c.get(f"/api/domains/{did}/checks").json()["items"]
    assert len(hist) >= 2 and hist[0]["kind"] == "full"
    # Postfach: angelegt, aber ohne Mailcow 'pending_infrastructure'
    mb = mailbox(c, did, "info")
    assert (mb["address"], mb["sync_state"], mb["infrastructure_pending"]) == (f"info@{name}", "pending_infrastructure", True)
    assert c.get("/api/mail/infrastructure").json()["state"] == "pending_infrastructure"
    with as_worker_pool():
        assert w_domains.sync_round(force=True) == 0           # Reconciler ruht
    r = c.post(f"/api/mail/mailboxes/{mb['mailbox_id']}/app-passwords", json={"name": "Phone"})
    assert (r.status_code, r.json()["error"]) == (503, "pending_infrastructure")
    # nie abgeglichen → sofort gelöscht; Domain danach löschbar
    assert c.delete(f"/api/mail/mailboxes/{mb['mailbox_id']}").status_code == 204
    assert c.get(f"/api/mail/mailboxes/{mb['mailbox_id']}").status_code == 404
    assert c.delete(f"/api/domains/{did}").status_code == 204
    assert c.get(f"/api/domains/{did}").status_code == 404


# ===================================================================================================== Rollen
def test_roles(api, orgs, su):
    a, _ = orgs
    owner = api(a)
    d = new_domain(owner)
    verify(su, d["domain_id"])
    mb = mailbox(owner, d["domain_id"], "team")
    for role in ("viewer", "sender"):
        c = api(a, role)
        assert c.get("/api/domains").status_code == 200
        assert c.get("/api/mail/mailboxes").status_code == 200
        assert c.get("/api/mail/storage").status_code == 200
        assert c.post("/api/domains", json={"domain": dom_name()}).status_code == 403
        assert c.post(f"/api/domains/{d['domain_id']}/check").status_code == 403
        assert c.delete(f"/api/domains/{d['domain_id']}").status_code == 403
        assert c.patch("/api/mail/settings", json={"external_forwarding": True}).status_code == 403
        assert c.post("/api/mail/mailboxes", json={"domain_id": d["domain_id"], "local_part": "x", "kind": "shared",
                                                   "display_name": "X"}).status_code == 403
        assert c.patch(f"/api/mail/mailboxes/{mb['mailbox_id']}", json={"display_name": "Y"}).status_code == 403
        assert c.put(f"/api/mail/mailboxes/{mb['mailbox_id']}/forwarding", json={"addresses": []}).status_code == 403
        assert c.put(f"/api/mail/mailboxes/{mb['mailbox_id']}/members/{a['user']}", json={}).status_code == 403
        assert c.post("/api/mail/aliases", json={"domain_id": d["domain_id"], "local_part": "y",
                                                 "target_mailbox_ids": [mb["mailbox_id"]]}).status_code == 403
    admin = api(a, "admin")
    assert admin.post("/api/domains", json={"domain": dom_name()}).status_code == 201
    assert admin.patch(f"/api/mail/mailboxes/{mb['mailbox_id']}", json={"display_name": "Team"}).json()["display_name"] == "Team"


# ===================================================================================================== Mandantentrennung
def test_tenant_isolation(api, orgs, su):
    a, b = orgs
    ca, cb = api(a), api(b)
    d = new_domain(ca)
    verify(su, d["domain_id"])
    mb = mailbox(ca, d["domain_id"], "sales")
    al = ca.post("/api/mail/aliases", json={"domain_id": d["domain_id"], "local_part": "s",
                                            "target_mailbox_ids": [mb["mailbox_id"]]}).json()
    li = ca.post("/api/mail/lists", json={"domain_id": d["domain_id"], "local_part": "all", "display_name": "Alle",
                                          "members": [{"mailbox_id": mb["mailbox_id"]}]}).json()
    did, mid = d["domain_id"], mb["mailbox_id"]
    for path in (f"/api/domains/{did}", f"/api/domains/{did}/dns", f"/api/domains/{did}/checks", f"/api/mail/mailboxes/{mid}",
                 f"/api/mail/mailboxes/{mid}/app-passwords", f"/api/mail/aliases/{al['alias_id']}", f"/api/mail/lists/{li['list_id']}"):
        assert cb.get(path).status_code == 404, path
    assert cb.post(f"/api/domains/{did}/check").status_code == 404
    assert cb.post(f"/api/domains/{did}/verify").status_code == 404
    assert cb.patch(f"/api/domains/{did}", json={"dmarc_policy": "reject"}).status_code == 404
    assert cb.delete(f"/api/domains/{did}").status_code == 404
    assert cb.patch(f"/api/mail/mailboxes/{mid}", json={"display_name": "X"}).status_code == 404
    assert cb.put(f"/api/mail/mailboxes/{mid}/forwarding", json={"addresses": []}).status_code == 404
    assert cb.delete(f"/api/mail/mailboxes/{mid}").status_code == 404
    assert cb.delete(f"/api/mail/aliases/{al['alias_id']}").status_code == 404
    assert cb.patch(f"/api/mail/lists/{li['list_id']}", json={"display_name": "X"}).status_code == 404
    r = cb.post("/api/mail/mailboxes", json={"domain_id": did, "local_part": "evil", "kind": "shared", "display_name": "E"})
    assert r.status_code == 404
    db_ = new_domain(cb)
    verify(su, db_["domain_id"])
    r = cb.post("/api/mail/aliases", json={"domain_id": db_["domain_id"], "local_part": "x", "target_mailbox_ids": [mid]})
    assert (r.status_code, r.json()["details"]["fields"]["target_mailbox_ids"]) == (422, "unknown_mailbox")
    for path in ("/api/domains", "/api/mail/mailboxes", "/api/mail/aliases", "/api/mail/lists"):
        ids = json.dumps(cb.get(path).json())
        assert did not in ids and mid not in ids
    assert all(m["mailbox_id"] != mid for m in cb.get("/api/mail/storage").json()["mailboxes"])
    # direkt in der DB: RLS
    with connect("ccm_app") as c:
        c.execute("SELECT set_config('ccm.org_id', %s, false)", (b["org"],))
        assert c.execute("SELECT count(*) AS n FROM ccm.mailboxes WHERE mailbox_id = %s", (mid,)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM ccm.mail_domains WHERE domain_id = %s", (did,)).fetchone()["n"] == 0


# ===================================================================================================== Adressen, Kontingent
def test_addresses_and_validation(api, orgs, su):
    a, _ = orgs
    c = api(a)
    d = new_domain(c)
    verify(su, d["domain_id"])
    mailbox(c, d["domain_id"], "info")
    r = c.post("/api/mail/aliases", json={"domain_id": d["domain_id"], "local_part": "info", "target_addresses": [f"x@{d['domain']}"]})
    assert (r.status_code, r.json()["error"]) == (409, "address_taken")
    r = c.post("/api/mail/lists", json={"domain_id": d["domain_id"], "local_part": "INFO", "display_name": "L"})
    assert (r.status_code, r.json()["error"]) == (409, "address_taken")
    r = c.post("/api/mail/mailboxes", json={"domain_id": d["domain_id"], "local_part": "info", "kind": "shared", "display_name": "I"})
    assert (r.status_code, r.json()["error"]) == (409, "address_taken")
    for lp in ("a..b", ".x", "x y", "mailer-daemon", "ä"):
        r = c.post("/api/mail/mailboxes", json={"domain_id": d["domain_id"], "local_part": lp, "kind": "shared", "display_name": "I"})
        assert r.status_code == 422, lp
    base = {"domain_id": d["domain_id"], "local_part": "q", "display_name": "Q"}
    assert c.post("/api/mail/mailboxes", json={**base, "kind": "shared", "quota_bytes": 100 * MIB + 1}).status_code == 422
    assert c.post("/api/mail/mailboxes", json={**base, "kind": "personal"}).status_code == 422          # ohne owner
    other = uuid.uuid4()
    r = c.post("/api/mail/mailboxes", json={**base, "kind": "personal", "owner_user_id": str(other)})
    assert r.json()["details"]["fields"]["owner_user_id"] == "not_a_member"
    mk = new_domain(c, None, "marketing")
    verify(su, mk["domain_id"])
    r = c.post("/api/mail/mailboxes", json={**base, "domain_id": mk["domain_id"], "kind": "shared"})
    assert (r.status_code, r.json()["error"]) == (422, "purpose_mismatch")


def test_storage_quota(api, orgs, su):
    a, _ = orgs
    c = api(a)
    plan = "tiny-" + uuid.uuid4().hex[:6]
    su.execute("INSERT INTO ccm.plans(plan_id, name, monthly_cap, storage_bytes) VALUES (%s,'Tiny',100,%s)", (plan, 300 * MIB))
    su.execute("UPDATE ccm.orgs SET plan_id = %s WHERE org_id = %s", (plan, a["org"]))
    d = new_domain(c)
    verify(su, d["domain_id"])
    m1 = mailbox(c, d["domain_id"], "one", quota=200 * MIB)
    r = c.post("/api/mail/mailboxes", json={"domain_id": d["domain_id"], "local_part": "two", "kind": "shared", "display_name": "T",
                                            "quota_bytes": 200 * MIB})
    assert (r.status_code, r.json()["error"], r.json()["details"]["kind"]) == (429, "limit_reached", "storage_bytes")
    mailbox(c, d["domain_id"], "three", quota=100 * MIB)
    r = c.patch(f"/api/mail/mailboxes/{m1['mailbox_id']}", json={"quota_bytes": 250 * MIB})
    assert r.status_code == 429
    assert c.patch(f"/api/mail/mailboxes/{m1['mailbox_id']}", json={"quota_bytes": 150 * MIB}).status_code == 200
    s = c.get("/api/mail/storage").json()
    assert (s["limit"], s["mailbox_allocated_bytes"], s["available_bytes"]) == (300 * MIB, 250 * MIB, 50 * MIB)
    assert {m["address"] for m in s["mailboxes"]} == {f"one@{d['domain']}", f"three@{d['domain']}"}


# ===================================================================================================== Externe Weiterleitung
def test_external_forwarding_gate(api, orgs, su):
    a, _ = orgs
    c = api(a)
    d = new_domain(c)
    verify(su, d["domain_id"], synced=True)
    m1, m2 = mailbox(c, d["domain_id"], "anna", "personal", a["user"]), mailbox(c, d["domain_id"], "office")
    url = f"/api/mail/mailboxes/{m1['mailbox_id']}/forwarding"
    r = c.put(url, json={"addresses": [m2["address"]], "keep_copy": True})
    assert r.status_code == 200 and r.json()["external_forwarding_targets"] == []
    r = c.put(url, json={"addresses": ["boss@private-mail.example.org"]})
    assert (r.status_code, r.json()["error"]) == (403, "external_forwarding_disabled")
    r = c.post("/api/mail/aliases", json={"domain_id": d["domain_id"], "local_part": "fw", "target_addresses": ["x@outside.vn"]})
    assert r.status_code == 403
    r = c.post("/api/mail/lists", json={"domain_id": d["domain_id"], "local_part": "l", "display_name": "L",
                                        "members": [{"email": "x@outside.vn"}]})
    assert r.status_code == 403
    assert c.put(url, json={"addresses": [m1["address"]]}).status_code == 422          # sich selbst
    assert api(a, "admin").patch("/api/mail/settings", json={"external_forwarding": True}).json()["external_forwarding"] is True
    c = api(a)
    r = c.put(url, json={"addresses": ["boss@outside.vn", m2["address"]], "keep_copy": False})
    assert r.status_code == 200 and r.json()["external_forwarding_targets"] == ["boss@outside.vn"]
    isolate(su, a["org"])

    def claimed():
        with connect("ccm_worker") as w:
            items = [x["j"] for x in w.execute("SELECT ccm.mail_sync_claim(200) AS j").fetchall()]
            su.execute("UPDATE ccm.mailboxes SET next_attempt_at = now() WHERE org_id = %s", (a["org"],))
            return next(i for i in items if i.get("id") == m1["mailbox_id"])
    it = claimed()
    assert it["forward_to"] == sorted(["boss@outside.vn", m2["address"]]) and it["forward_keep_copy"] is False
    c.patch("/api/mail/settings", json={"external_forwarding": False})
    it = claimed()
    assert it["forward_to"] == [m2["address"]]                  # externe Ziele fallen weg, sobald die Freigabe fehlt
    assert c.get(f"/api/mail/mailboxes/{m1['mailbox_id']}").json()["external_forwarding_targets"] == ["boss@outside.vn"]
    audit = [r["action"] for r in su.execute("SELECT action FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall()]
    assert audit.count("mail.external_forwarding") == 2 and "mailbox.forwarding" in audit


# ===================================================================================================== Reconciler
def test_reconciler_idempotent_and_lifecycle(api, orgs, su, fake_mc, monkeypatch):
    from ccm import dnscheck, w_domains
    a, _ = orgs
    c = api(a)
    d = new_domain(c)
    did, name = d["domain_id"], d["domain"]
    verify(su, did)
    su.execute("UPDATE ccm.mail_domains SET sync_state = 'pending' WHERE domain_id = %s", (did,))
    bob = add_member(su, a["org"], "sender")
    anna = mailbox(c, did, "anna", "personal", a["user"], quota=200 * MIB)
    assert anna["sync_state"] == "pending"
    office = mailbox(c, did, "office")
    assert c.put(f"/api/mail/mailboxes/{office['mailbox_id']}/members/{a['user']}",
                 json={"can_read": True, "can_send_as": True}).status_code == 200
    assert c.put(f"/api/mail/mailboxes/{office['mailbox_id']}/members/{bob}", json={"can_read": True}).status_code == 200
    c.put(f"/api/mail/mailboxes/{anna['mailbox_id']}/forwarding", json={"addresses": [office["address"]], "keep_copy": True})
    al = c.post("/api/mail/aliases", json={"domain_id": did, "local_part": "hello",
                                           "target_mailbox_ids": [anna["mailbox_id"], office["mailbox_id"]]}).json()
    li = c.post("/api/mail/lists", json={"domain_id": did, "local_part": "team", "display_name": "Team",
                                         "members": [{"mailbox_id": anna["mailbox_id"]}, {"mailbox_id": office["mailbox_id"]}]}).json()
    mod = c.post("/api/mail/lists", json={"domain_id": did, "local_part": "board", "display_name": "Board", "moderation": "moderated",
                                          "members": [{"mailbox_id": anna["mailbox_id"]}]}).json()
    assert mod["requires_list_processor"] is True
    isolate(su, a["org"])
    assert rounds() >= 6
    # Mailcow-Zustand
    dom = fake_mc.domains[name]
    assert dom["active"] == "1" and dom["quota"] == 5120 and dom["description"] == "ryhcc-mail"
    assert fake_mc.dkim[name]["dkim_selector"] == "dkim"
    mbx = fake_mc.mailboxes
    assert mbx[anna["address"]]["quota"] == 200 and mbx[anna["address"]]["active"] == "1"
    assert mbx[anna["address"]]["sender_acl"] == ["default", office["address"]]      # Senden-als gemeinsames Postfach
    assert mbx[office["address"]]["sender_acl"] == ["default"]
    by_addr = {x["address"]: x for x in fake_mc.aliases.values()}
    assert by_addr[anna["address"]]["goto"] == f"{anna['address']},{office['address']}"   # Weiterleitung mit Kopie
    assert set(by_addr[al["address"]]["goto"].split(",")) == {anna["address"], office["address"]}
    assert set(by_addr[li["address"]]["goto"].split(",")) == {anna["address"], office["address"]}
    assert mod["address"] not in by_addr                                                # moderiert: nicht in Mailcow
    # Datenbank
    row = su.execute("SELECT * FROM ccm.mail_domains WHERE domain_id = %s", (did,)).fetchone()
    assert row["dkim_txt"] == DKIM and row["mailcow_synced_at"] and row["sync_state"] == "synced"
    states = {r["address"]: (r["sync_state"], r["last_error"]) for r in su.execute(
        "SELECT address, sync_state, last_error FROM ccm.mail_lists WHERE org_id = %s", (a["org"],)).fetchall()}
    assert states[mod["address"]] == ("unsupported", "list_processor_required") and states[li["address"]][0] == "synced"
    assert c.get(f"/api/mail/mailboxes/{anna['mailbox_id']}").json()["sync_state"] == "synced"
    recs = {r["key"]: r for r in c.get(f"/api/domains/{did}/dns").json()["records"]}
    assert recs["dkim"]["value"] == DKIM and not recs["dkim"].get("pending")
    # zweiter Durchlauf mit allem auf 'pending': keine neuen Objekte (nur Lesen/Ändern), gleiche Alias-IDs
    adds, ids = len(fake_mc.adds()), sorted(fake_mc.aliases)
    for t in ("mail_domains", "mailboxes", "mail_aliases", "mail_lists"):
        su.execute(f"UPDATE ccm.{t} SET sync_state = 'pending', next_attempt_at = now() WHERE org_id = %s", (a["org"],))
    assert rounds() >= 6
    assert len(fake_mc.adds()) == adds and sorted(fake_mc.aliases) == ids
    assert rounds() == 0
    # DNS vollständig richtig → Domain aktiv
    fake = FakeResolver(
        txt={f"_ryhcc-verify.{name}": [f"ryhcc-verify={row['verify_token']}"], name: [f"v=spf1 include:{SPF_INC} ~all"],
             SPF_INC: ["v=spf1 ip4:192.0.2.1 -all"], f"dkim._domainkey.{name}": [DKIM], f"_dmarc.{name}": ["v=DMARC1; p=none"]},
        mx={name: [(10, HOST)]}, cname={f"autodiscover.{name}": [HOST], f"autoconfig.{name}": [HOST]})
    monkeypatch.setattr(dnscheck, "resolver", lambda: fake)
    chk = c.post(f"/api/domains/{did}/check").json()
    assert chk["ready"] is True and chk["overall"] == "warning" and chk["domain"]["status"] == "active"   # DMARC p=none: Hinweis
    # Verbrauch aus Mailcow
    with as_worker_pool():
        w_domains.usage_round(force=True)
    s = c.get("/api/mail/storage").json()
    assert s["mailbox_used_bytes"] >= 4096 * 2 and s["usage_source"] == "mailcow"
    # App-Passwort: nur einmal sichtbar, nie gespeichert
    r = c.post(f"/api/mail/mailboxes/{anna['mailbox_id']}/app-passwords", json={"name": "Thunderbird", "protocols": ["imap", "smtp"]})
    assert r.status_code == 201, r.text
    ap = r.json()
    assert len(ap["password"]) >= 24 and ap["username"] == anna["address"] and ap["clients"]["imap"]["host"] == HOST
    remote = next(x for x in fake_mc.app.values() if x["name"] == f"ryhcc-{ap['app_password_id']}")
    assert remote["mailbox"] == anna["address"] and remote["protocols"] == ["imap_access", "smtp_access"]
    lst = c.get(f"/api/mail/mailboxes/{anna['mailbox_id']}/app-passwords").json()["items"]
    assert [x["app_password_id"] for x in lst] == [ap["app_password_id"]] and "password" not in lst[0]
    cols = [r["column_name"] for r in su.execute("""SELECT column_name FROM information_schema.columns
                                                     WHERE table_schema = 'ccm' AND table_name = 'mail_app_passwords'""").fetchall()]
    assert not [x for x in cols if "passw" in x and x != "app_password_id"]
    assert ap["password"] not in json.dumps(su.execute("SELECT * FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall(), default=str)
    # Mitglied mit Lesen + Senden-als bekommt ein App-Passwort für das gemeinsame Postfach
    assert c.post(f"/api/mail/mailboxes/{office['mailbox_id']}/app-passwords", json={"name": "x"}).status_code == 201
    assert c.delete(f"/api/mail/mailboxes/{anna['mailbox_id']}/app-passwords/{ap['app_password_id']}").status_code == 204
    assert not [x for x in fake_mc.app.values() if x["name"] == f"ryhcc-{ap['app_password_id']}"]
    # Löschen: 30 Tage deaktiviert, danach endgültig
    assert c.delete(f"/api/mail/mailboxes/{anna['mailbox_id']}").status_code == 204
    g = c.get(f"/api/mail/mailboxes/{anna['mailbox_id']}").json()
    assert g["status"] == "deleting" and g["delete_after"]
    rounds()
    assert fake_mc.mailboxes[anna["address"]]["active"] == "0"
    assert anna["address"] not in {x["address"] for x in fake_mc.aliases.values()}       # Weiterleitung entfernt
    assert set(by_addr[al["address"]]["goto"].split(",")) == {office["address"]}       # Alias ohne gelöschtes Postfach
    su.execute("UPDATE ccm.mailboxes SET delete_after = now() - interval '1 minute' WHERE mailbox_id = %s", (anna["mailbox_id"],))
    rounds()
    assert anna["address"] not in fake_mc.mailboxes
    assert su.execute("SELECT status FROM ccm.mailboxes WHERE mailbox_id = %s", (anna["mailbox_id"],)).fetchone()["status"] == "deleted"
    assert c.get(f"/api/mail/mailboxes/{anna['mailbox_id']}").status_code == 404
    # Adresse ist danach wieder frei
    mailbox(c, did, "anna")
    # Domain löschen erst, wenn leer
    assert c.delete(f"/api/domains/{did}").json()["error"] == "domain_in_use"


def test_reconciler_errors_backoff_and_no_secrets(api, orgs, su, fake_mc, capsys):
    from ccm import w_domains
    a, _ = orgs
    c = api(a)
    d = new_domain(c)
    verify(su, d["domain_id"])
    su.execute("UPDATE ccm.mail_domains SET sync_state = 'pending' WHERE domain_id = %s", (d["domain_id"],))
    fake_mc.fail = lambda m, p, b: httpx.Response(500, text=f"boom {KEY}") if p == "/add/domain" else None
    isolate(su, a["org"])
    assert rounds(1) == 1
    row = su.execute("SELECT * FROM ccm.mail_domains WHERE domain_id = %s", (d["domain_id"],)).fetchone()
    assert (row["sync_state"], row["sync_attempts"], row["last_error"]) == ("error", 1, "http_500")
    assert su.execute("SELECT %s > now() AS f", (row["next_attempt_at"],)).fetchone()["f"]
    assert rounds(1) == 0                                       # Backoff: nicht sofort erneut
    out = capsys.readouterr().out
    assert KEY not in out and d["domain"] not in out and "http_500" in out
    # Mailcow meldet fachlichen Fehler ("danger") → Code wird übernommen
    fake_mc.fail = lambda m, p, b: (httpx.Response(200, json=[{"type": "danger", "msg": ["Domain quota exceeded!"]}])
                                    if p == "/add/domain" else None)
    su.execute("UPDATE ccm.mail_domains SET next_attempt_at = now() WHERE domain_id = %s", (d["domain_id"],))
    rounds(1)
    row = su.execute("SELECT * FROM ccm.mail_domains WHERE domain_id = %s", (d["domain_id"],)).fetchone()
    assert (row["last_error"], row["sync_attempts"]) == ("domain_quota_exceeded", 2)
    # Zeitüberschreitung
    def timeout(m, p, b):
        raise httpx.ConnectTimeout("t")
    fake_mc.fail = timeout
    su.execute("UPDATE ccm.mail_domains SET next_attempt_at = now() WHERE domain_id = %s", (d["domain_id"],))
    rounds(1)
    assert su.execute("SELECT last_error FROM ccm.mail_domains WHERE domain_id = %s", (d["domain_id"],)).fetchone()["last_error"] \
        == "timeout"
    # wieder erreichbar → abgeglichen, Fehler zurückgesetzt
    fake_mc.fail = None
    su.execute("UPDATE ccm.mail_domains SET next_attempt_at = now() WHERE domain_id = %s", (d["domain_id"],))
    rounds()
    row = su.execute("SELECT * FROM ccm.mail_domains WHERE domain_id = %s", (d["domain_id"],)).fetchone()
    assert (row["sync_state"], row["sync_attempts"], row["last_error"]) == ("synced", 0, None)
    # falscher Schlüssel → auth_failed, App-Passwort-Erzeugung meldet mailcow_error (502), nichts gespeichert
    mb = mailbox(c, d["domain_id"], "x", "personal", a["user"])
    rounds()
    fake_mc.fail = lambda m, p, b: httpx.Response(401)
    r = c.post(f"/api/mail/mailboxes/{mb['mailbox_id']}/app-passwords", json={"name": "Phone", "protocols": ["imap"]})
    assert (r.status_code, r.json()["error"], r.json()["details"]["code"]) == (502, "mailcow_error", "auth_failed")
    assert su.execute("SELECT count(*) AS n FROM ccm.mail_app_passwords WHERE mailbox_id = %s", (mb["mailbox_id"],)).fetchone()["n"] == 0


def test_mailcow_client_units(fake_mc):
    """Client allein: idempotentes Anlegen, Fehlercodes ohne Inhalte."""
    from ccm import mailcow
    with mailcow.Mailcow.from_env() as mc:
        mc.ensure_domain("u.vn", True, 1024 * MIB)
        mc.ensure_domain("u.vn", False, 1024 * MIB)
        assert fake_mc.domains["u.vn"]["active"] == "0" and len(fake_mc.adds()) == 1
        assert mc.dkim("u.vn", "dkim") == DKIM and mc.dkim("u.vn", "dkim") == DKIM
        assert len([x for x in fake_mc.calls if x[1] == "/add/dkim"]) == 1
        i1 = mc.ensure_alias("a@u.vn", ["b@u.vn"], True)
        i2 = mc.ensure_alias("a@u.vn", ["c@u.vn"], True, i1)
        assert i1 == i2 and fake_mc.aliases[i1]["goto"] == "c@u.vn"
        mc.delete_alias("a@u.vn", i1)
        mc.delete_alias("a@u.vn", i1)                            # schon weg: kein Fehler
        fake_mc.fail = lambda m, p, b: httpx.Response(200, json=[{"type": "error", "msg": "Access denied <x@y>"}])
        with pytest.raises(mailcow.MailcowError) as e:
            mc.ensure_domain("v.vn", True, None)
        assert e.value.code == "access_denied"
    assert not mailcow.configured({"MAILCOW_API_URL": "http://x", "MAILCOW_API_KEY": " "})
