"""Stichprobe Rechte (datengetrieben aus dem Vertrag): jede Operation mit x-permission = <Recht> wird mit einer Rolle
aufgerufen, der dieses Recht fehlt (Rollenmatrix live aus ccm.role_permissions). Erwartet: 403 forbidden.
- 2xx  -> Verletzung (Test scheitert immer: echte Rechtelücke)
- 403 forbidden -> bestätigt
- anderes (404/409/422 … weil Testdaten fehlen) -> nicht prüfbar ohne Aufbau, zählt nicht zur Abdeckung
Betreiber: Mandantensitzung auf /api/admin/* -> 404; operator_admin-Operationen mit operator_readonly -> 403 forbidden.
Bericht: Abdeckung je Recht (mindestens eine Operation bestätigt)."""
from __future__ import annotations

import uuid
from collections import defaultdict

import pytest

from . import recorder, spec as S
from ..conftest import make_org

ROLE_ORDER = ("owner", "admin", "sender", "viewer")


def _value(prm: dict):
    sch = prm.get("schema") or {}
    if sch.get("format") == "uuid":
        return str(uuid.uuid4())
    if sch.get("type") == "integer":
        return 1
    if sch.get("type") == "boolean":
        return "false"
    if sch.get("enum"):
        return sch["enum"][0]
    return "x"


def _call(client, op: S.Operation):
    path, query, headers = op.path, {}, {}
    for prm in op.params:
        v = _value(op.spec.deref(prm) or prm)
        if prm.get("in") == "path":
            path = path.replace("{" + prm["name"] + "}", str(v))
        elif prm.get("in") == "query" and prm.get("required"):
            query[prm["name"]] = v
        elif prm.get("in") == "header" and prm.get("required") and prm["name"].lower() != "x-ccm-request":
            headers[prm["name"]] = str(uuid.uuid4())     # Idempotency-Key u. ä.; X-CCM-Request setzt die api-Fixture
    kw = {"params": query, "headers": headers}
    media = op.request_media()
    if op.method in ("POST", "PUT", "PATCH"):
        if any(m.startswith("multipart/") for m in media):
            kw["files"] = {"file": ("x.csv", b"email\nx@example.org\n", "text/csv")}
        else:
            kw["json"] = {}
    return client.request(op.method, path, **kw)


def test_permission_denied_sample(su, api, monkeypatch):
    sp = S.load()
    if sp is None:
        pytest.skip(S.SKIP_REASON)
    role_perms = defaultdict(set)
    for r in su.execute("SELECT role, permission FROM ccm.role_permissions").fetchall():
        role_perms[r["role"]].add(r["permission"])
    monkeypatch.setenv("CCM_AI_ENABLED", "1")       # KI-Endpunkte erreichbar machen (Anbieter wird nie aufgerufen: 403 vorher)
    clients = {}
    for role in ROLE_ORDER:
        o = make_org(su, f"perm-{role[:3]}-{uuid.uuid4().hex[:6]}")
        clients[role] = api(o, role)

    confirmed, tried, untestable = defaultdict(list), defaultdict(list), defaultdict(list)
    violations, no_role = [], set()
    for op in sp.ops:
        perm = op.permission
        if not isinstance(perm, str) or perm in ("public", "session") or perm.startswith("operator"):
            continue
        lacking = [r for r in ROLE_ORDER if perm not in role_perms[r]]
        if not lacking:
            no_role.add(perm)
            continue
        role = max(lacking, key=lambda r: len(role_perms[r]))     # Rolle, die dem Recht am nächsten ist
        r = _call(clients[role], op)
        code = r.json().get("error") if r.headers.get("content-type", "").startswith("application/json") and r.content else None
        tried[perm].append(op.key)
        if 200 <= r.status_code < 300:
            violations.append(f"{op.key} als {role} ohne {perm}: {r.status_code}")
        elif r.status_code == 403 and code == "forbidden":
            confirmed[perm].append(op.key)
        else:
            untestable[perm].append(f"{op.key} → {r.status_code} {code or ''}".strip())

    # Betreiber: Mandantensitzung sieht die Konsole nicht
    ops_admin = [o for o in sp.ops if str(o.permission or "").startswith("operator")]
    op_lines = []
    if ops_admin:
        r = clients["owner"].get("/api/admin/me")
        op_lines.append(f"  Mandant → GET /api/admin/me: {r.status_code} ({'ok' if r.status_code == 404 else 'ABWEICHUNG'})")
        if r.status_code != 404:
            violations.append(f"GET /api/admin/me für Mandanten: {r.status_code}")
        home = make_org(su, f"perm-op-{uuid.uuid4().hex[:6]}")
        oc = api(home, "viewer")
        u = su.execute("SELECT identity_issuer, identity_subject FROM ccm.users WHERE user_id = %s", (home["user"],)).fetchone()
        su.execute("""INSERT INTO ccm.operators(identity_issuer, identity_subject, display_name, role, created_by)
                      VALUES (%s,%s,'Op readonly','operator_readonly','test')""", (u["identity_issuer"], u["identity_subject"]))
        su.execute("UPDATE ccm.sessions SET mfa = true WHERE user_id = %s", (home["user"],))
        ok = bad = other = 0
        for op in ops_admin:
            if op.permission != "operator_admin":
                continue
            r = _call(oc, op)
            code = r.json().get("error") if r.content and r.headers.get("content-type", "").startswith("application/json") else None
            if 200 <= r.status_code < 300:
                bad += 1
                violations.append(f"{op.key} als operator_readonly: {r.status_code}")
            elif r.status_code == 403 and code == "forbidden":
                ok += 1
            else:
                other += 1
        op_lines.append(f"  operator_admin-Operationen als operator_readonly: {ok} bestätigt, {other} nicht prüfbar, {bad} Verletzungen")

    perms_all = sorted(set(tried) | no_role)
    testable = [p for p in perms_all if p in tried]
    cov = [p for p in testable if confirmed[p]]
    lines = [f"Rechte-Stichprobe: {len(cov)}/{len(testable)} Rechte mit bestätigtem 403 "
             f"({100 * len(cov) // max(1, len(testable))} %), {sum(map(len, confirmed.values()))}/"
             f"{sum(map(len, tried.values()))} Operationen bestätigt, {len(violations)} Verletzungen"]
    for p in testable:
        mark = "ok " if confirmed[p] else "-- "
        lines.append(f"  {mark}{p}: {len(confirmed[p])}/{len(tried[p])} bestätigt"
                     + (f"; nicht prüfbar: {', '.join(untestable[p][:4])}{' …' if len(untestable[p]) > 4 else ''}" if untestable[p] else ""))
    if no_role:
        lines.append(f"  Rechte, die jede Rolle hat (keine Negativprobe möglich): {', '.join(sorted(no_role))}")
    lines += op_lines
    if violations:
        lines.append("  VERLETZUNGEN:\n    " + "\n    ".join(violations))
    recorder.REPORTS["5-permissions"] = "\n".join(lines)
    assert not violations, "Operation ohne Recht erfolgreich: " + "; ".join(violations)
