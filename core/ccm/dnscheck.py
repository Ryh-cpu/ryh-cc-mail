"""DNS-Assistent: erwartete Einträge je Domain und Prüfung gegen öffentliche Resolver (dnspython, feste Timeouts).

Statuswerte je Eintrag: ok | missing | mismatch | warning; dazu ein maschinenlesbarer Code (für Texte in der Oberfläche)
und ggf. weitere Codes. Gesamt: ok | warning | error. „ready“ = alle Pflichteinträge stimmen (Domain kann aktiv werden).

Konfiguration (Umgebung):
  CCM_MAIL_HOST          Hostname des Mailservers (MX-Ziel, Autodiscover), z. B. mx1.mail.example.net – leer = Infrastruktur fehlt
  CCM_MAIL_SPF_INCLUDE   SPF-Include des Betreibers (z. B. spf.mail.example.net, dort ip4/ip6 des Mailservers) – leer = „mx“
  CCM_DMARC_RUA          optionale Sammeladresse für DMARC-Berichte (Vorschlag), CCM_TLSRPT_RUA für TLS-Berichte
  CCM_DNS_RESOLVERS      öffentliche Resolver, Komma-getrennt (Standard 1.1.1.1, 9.9.9.9, 8.8.8.8)
  CCM_DNS_TIMEOUT        Sekunden je Anfrage (Standard 2), Gesamtzeit je Abfrage 4 s
"""
from __future__ import annotations

import os
import re

VERIFY_LABEL = "_ryhcc-verify"
VERIFY_PREFIX = "ryhcc-verify="
SPF_LOOKUP_TERMS = ("include", "a", "mx", "ptr", "exists", "redirect")
SOFT_WARNINGS = {"spf_too_many_lookups", "spf_duplicate_mechanism", "spf_no_all", "mx_foreign_hosts"}
RANK = {"ok": 0, "warning": 1, "missing": 2, "mismatch": 3}


class DNSError(Exception):
    pass


class Resolver:
    """Dünne Hülle um dnspython. Leere Liste = kein Eintrag (NXDOMAIN/NoAnswer); DNSError = Zeitüberschreitung/Serverfehler."""

    def __init__(self, nameservers: list[str] | None = None, timeout: float | None = None):
        import dns.resolver
        self._dns = dns
        r = dns.resolver.Resolver(configure=False)
        r.nameservers = nameservers or [s.strip() for s in os.environ.get("CCM_DNS_RESOLVERS", "1.1.1.1,9.9.9.9,8.8.8.8").split(",")
                                        if s.strip()]
        r.timeout = float(timeout or os.environ.get("CCM_DNS_TIMEOUT", "2"))
        r.lifetime = r.timeout * 2
        self.r = r

    def _q(self, name: str, rtype: str):
        import dns.exception
        import dns.resolver
        try:
            return list(self.r.resolve(name, rtype, raise_on_no_answer=False) or [])
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []
        except (dns.exception.Timeout, dns.resolver.NoNameservers, dns.resolver.LifetimeTimeout):
            raise DNSError("timeout") from None
        except dns.exception.DNSException:
            raise DNSError("dns_error") from None

    def txt(self, name: str) -> list[str]:
        return [b"".join(r.strings).decode("utf-8", "replace") for r in self._q(name, "TXT")]

    def mx(self, name: str) -> list[tuple[int, str]]:
        return [(int(r.preference), r.exchange.to_text(omit_final_dot=True).lower()) for r in self._q(name, "MX")]

    def cname(self, name: str) -> list[str]:
        return [r.target.to_text(omit_final_dot=True).lower() for r in self._q(name, "CNAME")]


def resolver() -> Resolver:
    """Wird in Tests ersetzt (Fake-Resolver) – nie echte DNS-Abfragen in Tests."""
    return Resolver()


def config(env=os.environ) -> dict:
    host = (env.get("CCM_MAIL_HOST") or "").strip().lower().rstrip(".") or None
    return {"mail_host": host, "spf_include": (env.get("CCM_MAIL_SPF_INCLUDE") or "").strip().lower().rstrip(".") or None,
            "dmarc_rua": (env.get("CCM_DMARC_RUA") or "").strip().lower() or None,
            "tlsrpt_rua": (env.get("CCM_TLSRPT_RUA") or env.get("CCM_DMARC_RUA") or "").strip().lower() or None}


# =====================================================================================================
# Erwartete Einträge
# =====================================================================================================
def _rec(key: str, rtype: str, domain: str, label: str, value: str | None, required: bool, explain: str, **kw) -> dict:
    name = domain if label == "@" else f"{label}.{domain}"
    return {"key": key, "type": rtype, "host": label, "name": name, "value": value, "required": required, "ttl": 3600,
            "explain": explain, **kw}


def spf_value(cfg: dict) -> str:
    return f"v=spf1 include:{cfg['spf_include']} ~all" if cfg.get("spf_include") else "v=spf1 mx ~all"


def dmarc_value(d: dict, cfg: dict) -> str:
    rua = d.get("dmarc_rua") or cfg.get("dmarc_rua")
    return f"v=DMARC1; p={d.get('dmarc_policy') or 'none'}" + (f"; rua=mailto:{rua}" if rua else "") + "; adkim=r; aspf=r"


def mta_sts_id(d: dict) -> str:
    at = d.get("verified_at") or d.get("created_at")
    return at.strftime("%Y%m%d%H%M") if hasattr(at, "strftime") else "1"


def expected_records(d: dict, cfg: dict | None = None) -> list[dict]:
    """d: Zeile aus ccm.mail_domains. Werte, die noch fehlen (Mailserver, DKIM), sind None und pending=True."""
    cfg = cfg or config()
    dom, host = d["domain"], cfg.get("mail_host")
    out = [_rec("ownership", "TXT", dom, VERIFY_LABEL, f"{VERIFY_PREFIX}{d['verify_token']}", True, "dns.explain.ownership")]
    if d["purpose"] == "marketing":
        for i, r in enumerate(d.get("marketing_records") or []):
            name = str(r.get("name", "")).lower().rstrip(".")
            label = "@" if name in ("", "@", dom) else (name[: -len(dom) - 1] if name.endswith("." + dom) else name)
            out.append(_rec(f"marketing_{i}", str(r.get("type", "TXT")).upper(), dom, label, str(r.get("value", "")), True,
                            "dns.explain.marketing", priority=r.get("priority")))
        if not d.get("marketing_records"):
            out.append({"key": "marketing_pending", "type": None, "host": None, "name": dom, "value": None, "required": False,
                        "ttl": None, "explain": "dns.explain.marketing_pending", "pending": True})
        return out
    out.append(_rec("mx", "MX", dom, "@", host, True, "dns.explain.mx", priority=10, pending=host is None))
    out.append(_rec("spf", "TXT", dom, "@", spf_value(cfg), True, "dns.explain.spf"))
    out.append(_rec("dkim", "TXT", dom, f"{d.get('dkim_selector') or 'dkim'}._domainkey", d.get("dkim_txt"), True,
                    "dns.explain.dkim", pending=not d.get("dkim_txt")))
    out.append(_rec("dmarc", "TXT", dom, "_dmarc", dmarc_value(d, cfg), False, "dns.explain.dmarc",
                    suggestion="dns.suggest.dmarc_quarantine" if (d.get("dmarc_policy") or "none") == "none" else None))
    out.append(_rec("autodiscover", "CNAME", dom, "autodiscover", host, False, "dns.explain.autodiscover", pending=host is None))
    out.append(_rec("autoconfig", "CNAME", dom, "autoconfig", host, False, "dns.explain.autoconfig", pending=host is None))
    if d.get("mta_sts"):
        out.append(_rec("mta_sts", "TXT", dom, "_mta-sts", f"v=STSv1; id={mta_sts_id(d)}", False, "dns.explain.mta_sts"))
        out.append(_rec("mta_sts_host", "CNAME", dom, "mta-sts", host, False, "dns.explain.mta_sts_host", pending=host is None))
    if d.get("tls_rpt"):
        rua = cfg.get("tlsrpt_rua")
        out.append(_rec("tls_rpt", "TXT", dom, "_smtp._tls", f"v=TLSRPTv1; rua=mailto:{rua}" if rua else None, False,
                        "dns.explain.tls_rpt", pending=rua is None))
    return out


# =====================================================================================================
# Auswertung einzelner Einträge (reine Funktionen, mit Fake-Resolver testbar)
# =====================================================================================================
def _res(key: str, status: str, code: str, found=None, codes=None, **details) -> dict:
    r = {"key": key, "status": status, "code": code, "found": [str(f)[:600] for f in (found or [])][:10]}
    if codes:
        r["codes"] = codes
    if details:
        r["details"] = details
    return r


def _worst(codes: list[tuple[str, str]]) -> tuple[str, str]:
    return max(codes, key=lambda x: RANK[x[0]])


def spf_terms(record: str) -> list[str]:
    return [t for t in record.strip().split()[1:] if t]


def spf_lookups(record: str, rv, depth: int = 0, seen: set | None = None) -> int:
    """Zählt DNS-Abfragen nach RFC 7208 §4.6.4 (include, a, mx, ptr, exists, redirect), rekursiv über include/redirect."""
    seen = seen if seen is not None else set()
    n = 0
    for t in spf_terms(record):
        term = t.lstrip("+-~?").lower()
        mech = re.split(r"[:=/]", term, maxsplit=1)[0]
        if mech not in SPF_LOOKUP_TERMS:
            continue
        n += 1
        if mech in ("include", "redirect") and depth < 10:
            target = term.split(":" if mech == "include" else "=", 1)[-1]
            if target and target not in seen:
                seen.add(target)
                try:
                    sub = [x for x in rv.txt(target) if x.lower().startswith("v=spf1")]
                except DNSError:
                    sub = []
                if len(sub) == 1:
                    n += spf_lookups(sub[0], rv, depth + 1, seen)
    return n


def check_spf(domain: str, cfg: dict, rv) -> dict:
    recs = [t for t in rv.txt(domain) if t.lower().startswith("v=spf1")]
    if not recs:
        return _res("spf", "missing", "spf_missing")
    if len(recs) > 1:
        return _res("spf", "mismatch", "spf_multiple_records", recs)
    rec = recs[0]
    terms = [t.lower() for t in spf_terms(rec)]
    found: list[tuple[str, str]] = []
    bare = [t.lstrip("+-~?") for t in terms]
    if len(set(bare)) != len(bare):
        found.append(("warning", "spf_duplicate_mechanism"))
    if any(t in ("all", "+all") for t in terms):
        found.append(("mismatch", "spf_allow_all"))
    if not any(b == "all" for b in bare) and not any(b.startswith("redirect=") for b in bare):
        found.append(("warning", "spf_no_all"))
    need = f"include:{cfg['spf_include']}" if cfg.get("spf_include") else None
    if need and need not in bare:
        found.append(("mismatch", "spf_include_missing"))
    if not need and "mx" not in bare and not any(b.startswith("a:") or b.startswith("mx:") for b in bare):
        found.append(("mismatch", "spf_mail_host_missing"))
    lookups = spf_lookups(rec, rv)
    if lookups > 10:
        found.append(("warning", "spf_too_many_lookups"))
    if not found:
        return _res("spf", "ok", "spf_ok", recs, lookups=lookups)
    st, code = _worst(found)
    return _res("spf", st, code, recs, codes=[c for _, c in found], lookups=lookups)


def dkim_tags(txt: str) -> dict:
    tags = {}
    for part in txt.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            tags[k.strip().lower()] = re.sub(r"\s+", "", v)
    return tags


def check_dkim(domain: str, selector: str, expected: str | None, rv) -> dict:
    name = f"{selector}._domainkey.{domain}"
    recs = rv.txt(name)
    keys = [dkim_tags(r) for r in recs if "p=" in r.replace(" ", "")]
    if not expected:
        return _res("dkim", "warning", "dkim_key_pending", recs)
    if not keys:
        return _res("dkim", "missing", "dkim_missing")
    want = dkim_tags(expected).get("p", "")
    if any(k.get("p") == want and want for k in keys):
        return _res("dkim", "ok", "dkim_ok", recs)
    if any(k.get("p") == "" for k in keys):
        return _res("dkim", "mismatch", "dkim_revoked", recs)
    return _res("dkim", "mismatch", "dkim_key_mismatch", recs)


def dmarc_parse(txt: str) -> dict:
    return {k: v for k, v in ((p.split("=", 1)[0].strip().lower(), p.split("=", 1)[1].strip())
                              for p in txt.split(";") if "=" in p)}


def check_dmarc(domain: str, rv) -> dict:
    recs = [t for t in rv.txt(f"_dmarc.{domain}") if t.replace(" ", "").lower().startswith("v=dmarc1")]
    if not recs:
        return _res("dmarc", "missing", "dmarc_missing")
    if len(recs) > 1:
        return _res("dmarc", "mismatch", "dmarc_multiple_records", recs)
    tags = dmarc_parse(recs[0])
    pol = tags.get("p", "").lower()
    if pol not in ("none", "quarantine", "reject"):
        return _res("dmarc", "mismatch", "dmarc_invalid", recs)
    details = {"policy": pol, "rua": tags.get("rua"), "pct": tags.get("pct")}
    if pol == "none":
        return _res("dmarc", "warning", "dmarc_policy_none", recs, **details)
    return _res("dmarc", "ok", "dmarc_ok", recs, **details)


def check_mx(domain: str, host: str | None, rv) -> dict:
    mx = rv.mx(domain)
    found = [f"{p} {h}" for p, h in sorted(mx)]
    if not host:
        return _res("mx", "warning", "mail_host_pending", found)
    if not mx:
        return _res("mx", "missing", "mx_missing")
    hosts = {h.rstrip(".") for _, h in mx}
    if host not in hosts:
        return _res("mx", "mismatch", "mx_wrong_host", found)
    if hosts != {host}:
        return _res("mx", "warning", "mx_foreign_hosts", found)
    return _res("mx", "ok", "mx_ok", found)


def check_ownership(domain: str, token: str, rv) -> dict:
    recs = rv.txt(f"{VERIFY_LABEL}.{domain}")
    if f"{VERIFY_PREFIX}{token}" in [r.strip() for r in recs]:
        return _res("ownership", "ok", "ownership_ok", recs)
    if not recs:
        return _res("ownership", "missing", "ownership_missing")
    return _res("ownership", "mismatch", "ownership_token_mismatch", recs)


def check_cname(key: str, name: str, target: str | None, rv) -> dict:
    got = rv.cname(name)
    if not target:
        return _res(key, "warning", "mail_host_pending", got)
    if not got:
        return _res(key, "missing", f"{key}_missing")
    return _res(key, "ok", f"{key}_ok", got) if target in got else _res(key, "mismatch", f"{key}_wrong_target", got)


def check_txt_prefix(key: str, name: str, prefix: str, rv) -> dict:
    recs = [t for t in rv.txt(name) if t.replace(" ", "").lower().startswith(prefix.lower())]
    if not recs:
        return _res(key, "missing", f"{key}_missing")
    if len(recs) > 1:
        return _res(key, "mismatch", f"{key}_multiple_records", recs)
    return _res(key, "ok", f"{key}_ok", recs)


def check_exact(rec: dict, rv) -> dict:
    """Marketing-Einträge (vom Betreiber hinterlegt): exakter Vergleich."""
    key, t, name, val = rec["key"], rec["type"], rec["name"], (rec["value"] or "").strip()
    if t == "MX":
        got = [h for _, h in rv.mx(name)]
        want = val.split()[-1].lower().rstrip(".") if val else ""
    elif t == "CNAME":
        got, want = rv.cname(name), val.lower().rstrip(".")
    else:
        got, want = [x.strip() for x in rv.txt(name)], val
    if not got:
        return _res(key, "missing", "record_missing")
    norm = (lambda s: re.sub(r"\s+", "", s).lower())
    return _res(key, "ok", "record_ok", got) if any(norm(g) == norm(want) for g in got) else _res(key, "mismatch", "record_mismatch", got)


def _safe(fn, key: str, *a) -> dict:
    try:
        return fn(*a)
    except DNSError:
        return _res(key, "warning", "dns_error")


def evaluate(d: dict, cfg: dict | None = None, rv=None) -> dict:
    """Vollständige Prüfung einer Domain. -> {"overall", "ready", "results": [...]}"""
    cfg = cfg or config()
    rv = rv or resolver()
    dom = d["domain"]
    expected = expected_records(d, cfg)
    req = {r["key"]: r["required"] for r in expected}
    results = [_safe(check_ownership, "ownership", dom, d["verify_token"], rv)]
    if d["purpose"] == "marketing":
        for r in expected:
            if r["key"].startswith("marketing_") and r.get("value"):
                results.append(_safe(check_exact, r["key"], r, rv))
    else:
        host = cfg.get("mail_host")
        results.append(_safe(check_mx, "mx", dom, host, rv))
        results.append(_safe(check_spf, "spf", dom, cfg, rv))
        results.append(_safe(check_dkim, "dkim", dom, d.get("dkim_selector") or "dkim", d.get("dkim_txt"), rv))
        results.append(_safe(check_dmarc, "dmarc", dom, rv))
        results.append(_safe(check_cname, "autodiscover", "autodiscover", f"autodiscover.{dom}", host, rv))
        results.append(_safe(check_cname, "autoconfig", "autoconfig", f"autoconfig.{dom}", host, rv))
        if d.get("mta_sts"):
            results.append(_safe(check_txt_prefix, "mta_sts", "mta_sts", f"_mta-sts.{dom}", "v=STSv1", rv))
            results.append(_safe(check_cname, "mta_sts_host", "mta_sts_host", f"mta-sts.{dom}", host, rv))
        if d.get("tls_rpt"):
            results.append(_safe(check_txt_prefix, "tls_rpt", "tls_rpt", f"_smtp._tls.{dom}", "v=TLSRPTv1", rv))
    for r in results:
        r["required"] = bool(req.get(r["key"], False))
    ready = all(r["status"] == "ok" or (r["status"] == "warning" and r["code"] in SOFT_WARNINGS)
                for r in results if r["required"])
    if d["purpose"] == "marketing" and not d.get("marketing_records"):
        ready = False
    if any(r["required"] and r["status"] in ("missing", "mismatch") for r in results):
        overall = "error"
    elif all(r["status"] == "ok" for r in results) and ready:
        overall = "ok"
    else:
        overall = "warning"
    return {"overall": overall, "ready": ready, "results": results}


def ownership(d: dict, rv=None) -> dict:
    rv = rv or resolver()
    return _safe(check_ownership, "ownership", d["domain"], d["verify_token"], rv)
