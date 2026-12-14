"""Statische Vertragsprüfungen (ohne HTTP):
  - Vertrag lässt sich zusammenführen (YAML, Namenskollisionen, auflösbare $ref)
  - registrierte Routen ↔ Operationen im Vertrag (wie tools/apicheck.sh, aber im Testlauf)
  - Fehlercode-Katalog (components.schemas.ErrorCode) enthält jeden Code, den die API ausgeben kann
  - x-permission / x-permission-conditional / x-feature / x-gates je Operation stimmen mit dem Code überein (AST)
Standard: Bericht am Ende der Ausgabe. CONTRACT_STRICT=1: Abweichungen lassen die Tests scheitern.
Vorschläge zum Nachtragen der Annotationen: Zeilen 'CONTRACT-ANNOTATE {...}' → node tools/apiannotate.js <log>."""
from __future__ import annotations

import os
import re

import pytest

from . import recorder, scan, spec as S

SPECIAL_PERMS = {"public", "session", "operator", "operator_admin"}
IGNORE_ROUTES: set = set()


@pytest.fixture(scope="module")
def sp():
    s = S.load()
    if s is None:
        pytest.skip(S.SKIP_REASON)
    return s


@pytest.fixture(scope="module")
def app():
    from ..conftest import _dsn
    os.environ.setdefault("CCM_DB_DSN", _dsn("ccm_app"))    # wie die api-Fixture; Pool öffnet erst beim ersten Zugriff
    from ccm import app as A
    return A.app


def _finish(name: str, title: str, problems: list[str], extra: str = ""):
    text = f"{title}: {'OK' if not problems else f'{len(problems)} Abweichungen'}"
    if problems:
        text += "\n  - " + "\n  - ".join(problems)
    if extra:
        text += "\n" + extra
    recorder.REPORTS[name] = text
    if problems and S.strict():
        pytest.fail(f"{title}: {len(problems)} Abweichungen (Bericht am Ende der Ausgabe)", pytrace=False)


def _norm(p: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", p)


def test_spec_merges(sp):
    _finish("1-merge", "Vertrag zusammenführen (Kollisionen, $ref, YAML)", list(sp.errors),
            f"  {len(sp.ops)} Operationen, {len((sp.doc.get('components') or {}).get('schemas') or {})} Schemas, "
            f"Version {(sp.doc.get('info') or {}).get('version')}")


def test_routes_match_spec(sp, app):
    impl = {(m, _norm(p)) for m, p, _ in scan.api_routes(app)} - IGNORE_ROUTES
    doc = {(o.method, _norm(o.path)): o for o in sp.ops}
    problems = [f"nicht im Vertrag: {m} {p}" for m, p in sorted(impl - set(doc))]
    problems += [f"im Vertrag, nicht implementiert: {m} {p} [{sp.origin.get(doc[(m, p)].key)}]" for m, p in sorted(set(doc) - impl)]
    _finish("2-routes", f"Routen ↔ Vertrag ({len(impl)} implementiert, {len(doc)} im Vertrag)", problems)


def test_error_catalogue_complete(sp):
    cat = sp.error_codes()
    emitted = scan.emitted_codes()
    recorder.ERRORS.update({k: sorted(s for s in v if s is not None) for k, v in emitted.items()})
    problems = []
    if not cat:
        problems.append("components.schemas.ErrorCode fehlt (api/fragments/errors.yaml)")
    for code in sorted(emitted):
        if cat and code not in cat:
            problems.append(f"Code '{code}' (Status {sorted(emitted[code], key=str)}) fehlt im Katalog")
            continue
        st = cat.get(code, {}).get("status") if cat else None
        doc_st = set(st if isinstance(st, list) else [st]) if st is not None else set()
        real = {s for s in emitted[code] if s is not None}
        if cat and real and not real <= doc_st:
            problems.append(f"Code '{code}': Status im Katalog {sorted(doc_st)} ≠ im Code {sorted(real)}")
    for code, meta in sorted(cat.items()):
        if not (meta.get("de") and meta.get("en")):
            problems.append(f"Code '{code}': Beschreibung de/en fehlt")
    stale = sorted(set(cat) - set(emitted))
    extra = f"  {len(emitted)} Codes im Code, {len(cat)} im Katalog"
    if stale:
        extra += f"; nur im Katalog (nicht im Python/SQL-Code gefunden, ggf. aus Bibliotheken/Weiterleitungen): {', '.join(stale)}"
    _finish("3-errors", "Fehlercode-Katalog", problems, extra)


def _as_list(v) -> list:
    if v in (None, "none", []):
        return []
    return [v] if isinstance(v, str) else list(v)


def test_operation_annotations_match_code(sp, app):
    perms = scan.permission_catalogue()
    problems, n = [], 0
    for m, path, route in scan.api_routes(app):
        if (m, path) in IGNORE_ROUTES:
            continue
        op = sp.find(m, re.sub(r"\{[^}]+\}", "x", path))
        if op is None or _norm(op.path) != _norm(path):
            continue                              # fehlt im Vertrag: test_routes_match_spec meldet das
        n += 1
        f = scan.route_facts(route)
        o, key = op.op, op.key
        want_perm, want_cond = f.permission(), f.conditional()
        db = set(_as_list(o.get("x-enforced-in-db")))
        feat_doc, gates_doc = set(_as_list(o.get("x-feature"))), set(_as_list(o.get("x-gates")))
        p = []
        for k in ("x-permission", "x-feature", "x-gates"):
            if k not in o:
                p.append(f"{k} fehlt")
        if "x-permission" in o and o["x-permission"] != want_perm:
            p.append(f"x-permission {o['x-permission']!r}, Code prüft {want_perm!r}")
        if sorted(_as_list(o.get("x-permission-conditional"))) != want_cond:
            p.append(f"x-permission-conditional {sorted(_as_list(o.get('x-permission-conditional')))}, Code {want_cond}")
        for x in _as_list(o.get("x-permission")) + _as_list(o.get("x-permission-conditional")):
            if x not in perms and x not in SPECIAL_PERMS:
                p.append(f"Recht {x!r} nicht in ccm.role_permissions")
        ann = sp.doc.get("x-annotations") or {}
        for x in feat_doc:
            if ann.get("features") and x not in ann["features"]:
                p.append(f"x-feature {x!r} nicht in x-annotations.features (openapi.yaml)")
        for x in gates_doc:
            if ann.get("gates") and x not in ann["gates"]:
                p.append(f"x-gates {x!r} nicht in x-annotations.gates (openapi.yaml)")
        if db - feat_doc - gates_doc:
            p.append(f"x-enforced-in-db {sorted(db - feat_doc - gates_doc)} steht nicht in x-feature/x-gates")
        if f.dynamic_need:
            p.append("need() mit nicht-literalem Recht – statisch nicht prüfbar")
        if "x-feature" in o:
            if f.features - feat_doc:
                p.append(f"x-feature fehlt: {sorted(f.features - feat_doc)}")
            if feat_doc - f.features - db:
                p.append(f"x-feature {sorted(feat_doc - f.features - db)} im Code nicht sichtbar (sonst x-enforced-in-db)")
        if "x-gates" in o:
            if f.gates - gates_doc:
                p.append(f"x-gates fehlt: {sorted(f.gates - gates_doc)}")
            if gates_doc - f.gates - db:
                p.append(f"x-gates {sorted(gates_doc - f.gates - db)} im Code nicht sichtbar (sonst x-enforced-in-db)")
        if p:
            problems += [f"{key}: {x}" for x in p]
            feats = sorted((f.features) | (feat_doc & db))
            recorder.ANNOTATE.append({
                "file": sp.origin.get(key), "method": m, "path": op.path, "x-permission": want_perm,
                "x-permission-conditional": want_cond,
                "x-feature": feats[0] if len(feats) == 1 else (feats or "none"),
                "x-gates": sorted(f.gates | (gates_doc & db))})
    _finish("4-annotations", f"x-permission/x-feature/x-gates ({n} Operationen)", problems)


def _status_doc(op, status: int, error: str | None) -> bool:
    r = (op.op.get("responses") or {}).get(str(status))
    if r is None:
        return False
    return error is None or error in str(r)


def test_plan_gates_declared(sp):
    """x-plan-gate: maschinenlesbare Tarifabhängigkeit. Pflicht für jede Operation, deren x-feature eine Funktion aus
    x-annotations.plan_gate_features enthält; Wirkung aus plan_gate_effects; deny/not_found mit dokumentierter Antwort."""
    ann = sp.doc.get("x-annotations") or {}
    req, effects = set(ann.get("plan_gate_features") or []), set(ann.get("plan_gate_effects") or [])
    problems, n = [], 0
    for o in sp.ops:
        feats = set(_as_list(o.op.get("x-feature"))) - {"none"}
        gates = o.op.get("x-plan-gate") or []
        declared = {g.get("feature") for g in gates if isinstance(g, dict)}
        n += bool(gates)
        for f in sorted((feats & req) - declared):
            problems.append(f"{o.key}: x-feature {f!r} ohne x-plan-gate")
        for g in gates:
            if not isinstance(g, dict):
                problems.append(f"{o.key}: x-plan-gate-Eintrag ist kein Objekt")
                continue
            f, e = g.get("feature"), g.get("effect")
            if f not in feats:
                problems.append(f"{o.key}: x-plan-gate {f!r} fehlt in x-feature")
            if e not in effects:
                problems.append(f"{o.key}: x-plan-gate-Wirkung {e!r} nicht in plan_gate_effects")
            if e == "deny" and not (g.get("status") == 403 and g.get("error") == "feature_disabled"
                                    and _status_doc(o, 403, "feature_disabled")):
                problems.append(f"{o.key}: deny verlangt status 403, error feature_disabled und dokumentierte 403-Antwort")
            if e == "not_found" and not (g.get("status") == 404 and _status_doc(o, 404, None)):
                problems.append(f"{o.key}: not_found verlangt status 404 und dokumentierte 404-Antwort")
    _finish("4b-plan-gates", f"x-plan-gate ({n} Operationen mit Tarifabhängigkeit)", problems)
