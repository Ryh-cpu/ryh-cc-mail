"""Mailserver-Betrieb (deploy/mailcow): statische Prüfungen OHNE Server, OHNE Netz, OHNE Datenbank.

Problem: Das Test-Image enthält nur core/ (Build-Kontext), nicht deploy/. Deshalb zwei Teile:
1. Immer (auch im Image/servertest): die erwartete Ausgabe von deploy/mailcow/dns-records.sh für die Beispiel-Eingabe
   "example.net 203.0.113.10 2001:db8::10" ist hier als GOLDEN eingebettet und wird gegen core/ccm/dnscheck.py geprüft –
   gleiche Werte wie expected_records(), und eine Kundendomain mit genau diesen Einträgen besteht evaluate() (Fake-Resolver
   aus den Golden-Zeilen, keine echten DNS-Abfragen).
2. Nur im Repo (deploy/mailcow sichtbar, z. B. Entwicklerrechner/CI oder Image mit -v <repo>/deploy:/deploy): GOLDEN ist identisch
   mit deploy/mailcow/testdata/dns-records.example.net.txt UND mit der echten Skriptausgabe; Skriptregeln (set -euo pipefail,
   DRY_RUN=1, Bestätigungswort, gepinnte Versionen); deploy/mailcow/selftest.sh läuft durch. Fehlt deploy/, werden diese
   Tests mit Begründung übersprungen.
Diese Tests belegen NICHT, dass Mailcow, DNS oder die Skripte auf einem echten Server funktionieren (dafür itest.sh).
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re
import shutil
import subprocess

import pytest

from ccm import dnscheck

GOLDEN = """\
; RyhCC Mail – DNS-Einträge für den Business-Mailserver (Plattform-Domain example.net)
; Erzeugt mit deploy/mailcow/dns-records.sh. TTL 3600 (vor einem IP-Wechsel auf 300 senken).
;
; Variablen für /opt/ryh-ccmail/.env auf ryh-ccmail-01:
;   CCM_MAIL_HOST=mx1.mail.example.net
;   CCM_MAIL_SPF_INCLUDE=spf.mail.example.net
;   CCM_DMARC_RUA=dmarc-reports@mail.example.net
;   CCM_TLSRPT_RUA=tls-reports@mail.example.net
;
; == 1. Beim Server-Anbieter: Reverse DNS (PTR) ==
; PTR 203.0.113.10 -> mx1.mail.example.net.
; PTR 2001:db8::10 -> mx1.mail.example.net.
;
; == 2. Beim DNS-Anbieter der Plattform-Domain example.net (nur die Zone mail.example.net, die Hauptdomain bleibt unberührt) ==
; Mail-Host (A/AAAA = PTR, FCrDNS) und SPF für den HELO-Namen
mx1.mail.example.net.                        3600 IN A     203.0.113.10
mx1.mail.example.net.                        3600 IN AAAA  2001:db8::10
mx1.mail.example.net.                        3600 IN TXT   "v=spf1 a -all"
; SPF-Include für alle Kundendomains (IP-Wechsel = nur dieser Eintrag)
spf.mail.example.net.                        3600 IN TXT   "v=spf1 ip4:203.0.113.10 ip6:2001:db8::10 -all"
; Mail-Zone der Plattform: Postfächer reports@/ops@, Aliasse postmaster@ abuse@ dmarc-reports@ tls-reports@
mail.example.net.                            3600 IN MX    10 mx1.mail.example.net.
mail.example.net.                            3600 IN TXT   "v=spf1 include:spf.mail.example.net -all"
; DKIM der Mail-Zone: Wert nach der Installation mit 'configure.sh dkim' ausgeben (Selektor dkim, 2048 Bit)
; dkim._domainkey.mail.example.net. 3600 IN TXT "v=DKIM1; k=rsa; p=<aus Mailcow>"
_dmarc.mail.example.net.                     3600 IN TXT   "v=DMARC1; p=none; rua=mailto:dmarc-reports@mail.example.net; adkim=r; aspf=r"
; Erlaubt DMARC-Berichte fremder Domains (Kundendomains) an dmarc-reports@mail.example.net (RFC 7489 §7.1)
*._report._dmarc.mail.example.net.           3600 IN TXT   "v=DMARC1"
; MTA-STS und TLS-Berichte (Policy liefert der Mail-Host unter https://mta-sts.mail.example.net/.well-known/mta-sts.txt)
_mta-sts.mail.example.net.                   3600 IN TXT   "v=STSv1; id=202612140000"
mta-sts.mail.example.net.                    3600 IN CNAME mx1.mail.example.net.
_smtp._tls.mail.example.net.                 3600 IN TXT   "v=TLSRPTv1; rua=mailto:tls-reports@mail.example.net"
; Client-Einrichtung (Thunderbird, Outlook, Apple Mail, RFC 6186/8314)
autoconfig.mail.example.net.                 3600 IN CNAME mx1.mail.example.net.
autodiscover.mail.example.net.               3600 IN CNAME mx1.mail.example.net.
_autodiscover._tcp.mail.example.net.         3600 IN SRV   0 1 443 mx1.mail.example.net.
_submissions._tcp.mail.example.net.          3600 IN SRV   0 1 465 mx1.mail.example.net.
_submission._tcp.mail.example.net.           3600 IN SRV   0 1 587 mx1.mail.example.net.
_imaps._tcp.mail.example.net.                3600 IN SRV   0 1 993 mx1.mail.example.net.
_imap._tcp.mail.example.net.                 3600 IN SRV   0 0 0 .
_pop3._tcp.mail.example.net.                 3600 IN SRV   0 0 0 .
_pop3s._tcp.mail.example.net.                3600 IN SRV   0 0 0 .
; Nur Let's Encrypt darf Zertifikate für die Mail-Zone ausstellen
mail.example.net.                            3600 IN CAA   0 issue "letsencrypt.org"
;
; == 3. Je Kundendomain (Beispiel kunde.example) – der DNS-Assistent von RyhCC Mail zeigt die echten Werte ==
; Pflicht: Eigentum, MX, SPF, DKIM. Empfohlen: DMARC (nach 2–4 Wochen sauberer Berichte p=quarantine).
; Optional (je Domain in RyhCC Mail einschaltbar): MTA-STS, TLS-RPT. Autodiscover/Autoconfig für Mail-Programme.
; Marketing-Subdomains (notify.*) bekommen NUR die Resend-Einträge – nie diesen MX/SPF.
_ryhcc-verify.kunde.example.                 3600 IN TXT   "ryhcc-verify=<token aus RyhCC Mail>"
kunde.example.                               3600 IN MX    10 mx1.mail.example.net.
kunde.example.                               3600 IN TXT   "v=spf1 include:spf.mail.example.net ~all"
dkim._domainkey.kunde.example.               3600 IN TXT   "<DKIM-Wert aus RyhCC Mail>"
_dmarc.kunde.example.                        3600 IN TXT   "v=DMARC1; p=none; rua=mailto:dmarc-reports@mail.example.net; adkim=r; aspf=r"
autodiscover.kunde.example.                  3600 IN CNAME mx1.mail.example.net.
autoconfig.kunde.example.                    3600 IN CNAME mx1.mail.example.net.
_mta-sts.kunde.example.                      3600 IN TXT   "v=STSv1; id=<JJJJMMTTHHMM>"
mta-sts.kunde.example.                       3600 IN CNAME mx1.mail.example.net.
_smtp._tls.kunde.example.                    3600 IN TXT   "v=TLSRPTv1; rua=mailto:tls-reports@mail.example.net"
"""

REPO = pathlib.Path(__file__).resolve().parents[2]
MC = REPO / "deploy" / "mailcow"
needs_repo = pytest.mark.skipif(not (MC / "dns-records.sh").exists(), reason="deploy/mailcow nicht im Test-Image (nur core/)")

CUST = "kunde.example"
TOKEN = "tok123"
DKIM = "v=DKIM1; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAfake"
VERIFIED = dt.datetime(2026, 12, 1, 9, 30, tzinfo=dt.timezone.utc)


def records(text: str = GOLDEN) -> list[dict]:
    out = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        name, ttl, cls, rtype, value = line.split(None, 4)
        assert cls == "IN" and ttl == "3600", line
        out.append({"name": name.rstrip(".").lower(), "type": rtype, "value": value.strip()})
    return out


def unq(v: str) -> str:
    return v[1:-1] if v.startswith('"') and v.endswith('"') else v


def env_from_golden(text: str = GOLDEN) -> dict:
    return dict(m.groups() for m in re.finditer(r"^;\s+(CCM_[A-Z_]+)=(\S+)$", text, re.M))


def domain_row(**kw) -> dict:
    d = {"domain": CUST, "verify_token": TOKEN, "purpose": "business", "dkim_selector": "dkim", "dkim_txt": DKIM,
         "dmarc_policy": "none", "dmarc_rua": None, "mta_sts": True, "tls_rpt": True, "created_at": VERIFIED,
         "verified_at": VERIFIED}
    d.update(kw)
    return d


class ZoneResolver:
    """Fake-Resolver aus Golden-Zeilen (Platzhalter durch Testwerte ersetzt) – keine echten DNS-Abfragen."""

    def __init__(self, recs: list[dict]):
        self.r = recs

    def _v(self, name, rtype):
        return [x["value"] for x in self.r if x["name"] == name.lower().rstrip(".") and x["type"] == rtype]

    def txt(self, name):
        return [unq(v) for v in self._v(name, "TXT")]

    def mx(self, name):
        return [(int(v.split()[0]), v.split()[1].rstrip(".").lower()) for v in self._v(name, "MX")]

    def cname(self, name):
        return [v.rstrip(".").lower() for v in self._v(name, "CNAME")]


def filled() -> list[dict]:
    subst = {"<token aus RyhCC Mail>": TOKEN, "<DKIM-Wert aus RyhCC Mail>": DKIM, "<JJJJMMTTHHMM>": dnscheck.mta_sts_id(domain_row())}
    out = []
    for r in records():
        v = r["value"]
        for k, s in subst.items():
            v = v.replace(k, s)
        out.append({**r, "value": v})
    return out


# ===================================================================================================== immer (auch im Image)
def test_golden_env_matches_dnscheck_config():
    env = env_from_golden()
    assert set(env) == {"CCM_MAIL_HOST", "CCM_MAIL_SPF_INCLUDE", "CCM_DMARC_RUA", "CCM_TLSRPT_RUA"}
    cfg = dnscheck.config(env)
    assert cfg == {"mail_host": "mx1.mail.example.net", "spf_include": "spf.mail.example.net",
                   "dmarc_rua": "dmarc-reports@mail.example.net", "tlsrpt_rua": "tls-reports@mail.example.net"}


def test_customer_records_equal_expected_records():
    """Abschnitt 3 der Skriptausgabe == dnscheck.expected_records() (gleiche Namen, Typen, Werte; Platzhalter nur dort,
    wo RyhCC Mail den Wert je Domain erzeugt: Token, DKIM, MTA-STS-ID)."""
    cfg = dnscheck.config(env_from_golden())
    exp = dnscheck.expected_records(domain_row(dkim_txt=None), cfg)
    cust = [r for r in records() if r["name"] == CUST or r["name"].endswith("." + CUST)]
    assert len(cust) == len(exp) == 10
    for e in exp:
        got = [r for r in cust if r["name"] == e["name"] and r["type"] == e["type"]]
        assert len(got) == 1, e["key"]
        v = got[0]["value"]
        if e["type"] == "MX":
            assert v == f"{e['priority']} {e['value']}.", e["key"]
        elif e["type"] == "CNAME":
            assert v == f"{e['value']}.", e["key"]
        elif "<" in v:
            assert e["key"] in ("ownership", "dkim", "mta_sts"), e["key"]
            if e["key"] == "ownership":
                assert unq(v).startswith(dnscheck.VERIFY_PREFIX)
            if e["key"] == "mta_sts":
                assert unq(v).startswith("v=STSv1; id=")
        else:
            assert unq(v) == e["value"], e["key"]


def test_customer_domain_with_golden_zone_passes_dnscheck():
    cfg = dnscheck.config(env_from_golden())
    res = dnscheck.evaluate(domain_row(), cfg, ZoneResolver(filled()))
    by = {r["key"]: r for r in res["results"]}
    assert res["ready"] is True
    for k in ("ownership", "mx", "spf", "dkim", "autodiscover", "autoconfig", "mta_sts", "mta_sts_host", "tls_rpt"):
        assert by[k]["status"] == "ok", (k, by[k])
    assert by["dmarc"]["code"] == "dmarc_policy_none"            # Start mit p=none, Hinweis auf quarantine
    assert by["spf"]["details"]["lookups"] == 1                   # include:spf.mail… zählt 1, ip4/ip6 keine
    assert res["overall"] == "warning"


def test_platform_zone_records():
    rv = ZoneResolver(filled())
    r = {(x["name"], x["type"]): x["value"] for x in records()}
    assert r[("mx1.mail.example.net", "A")] == "203.0.113.10"
    assert r[("mx1.mail.example.net", "AAAA")] == "2001:db8::10"
    assert unq(r[("spf.mail.example.net", "TXT")]) == "v=spf1 ip4:203.0.113.10 ip6:2001:db8::10 -all"
    assert unq(r[("mx1.mail.example.net", "TXT")]) == "v=spf1 a -all"
    assert unq(r[("*._report._dmarc.mail.example.net", "TXT")]) == "v=DMARC1"
    assert unq(r[("_mta-sts.mail.example.net", "TXT")]) == "v=STSv1; id=202612140000"
    assert unq(r[("_smtp._tls.mail.example.net", "TXT")]) == "v=TLSRPTv1; rua=mailto:tls-reports@mail.example.net"
    for srv, port in (("_submissions._tcp", 465), ("_submission._tcp", 587), ("_imaps._tcp", 993), ("_autodiscover._tcp", 443)):
        assert r[(f"{srv}.mail.example.net", "SRV")] == f"0 1 {port} mx1.mail.example.net."
    for srv in ("_imap._tcp", "_pop3._tcp", "_pop3s._tcp"):
        assert r[(f"{srv}.mail.example.net", "SRV")] == "0 0 0 ."              # nicht angeboten (RFC 6186)
    assert "letsencrypt.org" in r[("mail.example.net", "CAA")]
    cfg = dnscheck.config(env_from_golden())
    assert dnscheck.check_spf("mail.example.net", cfg, rv)["status"] == "ok"
    assert dnscheck.check_mx("mail.example.net", cfg["mail_host"], rv)["status"] == "ok"
    dm = dnscheck.check_dmarc("mail.example.net", rv)
    assert dm["details"]["rua"] == "mailto:dmarc-reports@mail.example.net"
    assert "; PTR 203.0.113.10 -> mx1.mail.example.net." in GOLDEN and "; PTR 2001:db8::10 -> mx1.mail.example.net." in GOLDEN
    # Resend-SPF nie im SPF der Mail-Zone oder der Kundendomain (Trennung Marketing/Business)
    assert "resend" not in GOLDEN.lower().replace("resend-einträge", "")


def test_golden_has_no_secrets_and_only_documentation_ips():
    assert not re.search(r"\b(?!203\.0\.113\.)\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", GOLDEN.replace("127.", ""))
    assert "p=MII" not in GOLDEN


# ===================================================================================================== nur im Repo
@needs_repo
def test_golden_file_identical():
    assert (MC / "testdata" / "dns-records.example.net.txt").read_text(encoding="utf-8") == GOLDEN


@needs_repo
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt")
def test_script_output_equals_golden():
    out = subprocess.run(["bash", str(MC / "dns-records.sh"), "example.net", "203.0.113.10", "2001:db8::10"],
                         capture_output=True, text=True, timeout=30, env={"STS_ID": "202612140000", "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    assert out.stdout == GOLDEN


@needs_repo
def test_script_rules():
    scripts = sorted(MC.glob("*.sh"))
    assert len(scripts) >= 15
    for s in scripts:
        head = s.read_text(encoding="utf-8").splitlines()[:25]
        assert "set -euo pipefail" in head, s.name
    lib = (MC / "lib.sh").read_text(encoding="utf-8")
    assert "\nDRY_RUN=${DRY_RUN:-1}\n" in lib
    for name in ("install.sh", "configure.sh", "backup.sh", "restore.sh", "upgrade.sh", "itest.sh", "cron.sh"):
        assert '. "$HERE/lib.sh"' in (MC / name).read_text(encoding="utf-8"), name
    assert "WIEDERHERSTELLEN" in (MC / "restore.sh").read_text(encoding="utf-8")
    versions = (MC / "versions.env").read_text(encoding="utf-8")
    assert re.search(r"^DOCKER_CE_VERSION=\d+\.\d+\.\d+$", versions, re.M)
    assert re.search(r"^ITEST_PYTHON_IMAGE=python:\d+\.\d+\.\d+-slim", versions, re.M)
    tag = re.search(r"^MAILCOW_TAG=(.*)$", versions, re.M).group(1)
    assert tag == "" or re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])[a-z]?", tag)
    for s in scripts:
        t = s.read_text(encoding="utf-8")
        assert not re.search(r"(python|docker|mailcow|image)\S*:latest\b", t), s.name
        assert not re.search(r"^DRY_RUN=\$\{DRY_RUN:-0\}", t, re.M), s.name


@needs_repo
@pytest.mark.skipif(shutil.which("bash") is None, reason="bash fehlt")
def test_selftest_script():
    out = subprocess.run(["bash", str(MC / "selftest.sh")], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-1000:]
