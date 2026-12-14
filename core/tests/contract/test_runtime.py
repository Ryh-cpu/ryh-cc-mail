"""Laufzeitprüfung: jede in dieser Testsitzung aufgezeichnete Anfrage/Antwort (alle TestClients) gegen den Vertrag.
Läuft immer zuletzt (plugin.pytest_collection_modifyitems). Prüft je Austausch:
  - Pfad + Methode dokumentiert
  - Status dokumentiert (Operation, default/4XX, oder Regel aus x-common-responses mit passendem Fehlercode)
  - JSON-Antwort gültig gegen das Antwortschema (JSON Schema 2020-12); Medientyp dokumentiert
  - Fehlerantworten: { error: string, details?: object }, Code im Katalog (components.schemas.ErrorCode)
  - angenommene JSON-Anfragen (2xx) gültig gegen das Anfrageschema (Vertragsdrift)
Standard: nur Bericht. CONTRACT_STRICT=1: jede Abweichung lässt den Test scheitern."""
from __future__ import annotations

import json
from collections import defaultdict

import os

import pytest

from . import recorder, spec as S

READ = {"GET", "HEAD", "OPTIONS"}
IGNORE_PATHS = {"/healthz"}


def _base(ct: str) -> str:
    return (ct or "").split(";")[0].strip().lower()


def _is_json(ct: str) -> bool:
    b = _base(ct)
    return b == "application/json" or b.endswith("+json")


def _media_match(content: dict, ct: str) -> str | None:
    b = _base(ct)
    if b in content:
        return b
    for k in content:
        if k == "*/*" or (k.endswith("/*") and b.startswith(k[:-1])):
            return k
    if _is_json(ct):
        for k in content:
            if _is_json(k):
                return k
    return None


def _cond(sp: S.Spec, op: S.Operation, when: str) -> bool:
    perm = op.permission
    return {
        "always": True,
        "authenticated": bool(op.security),
        "write": op.method not in READ and not op.path.startswith("/hooks/"),
        "permission": perm is None or (perm not in ("public", "session") and not str(perm).startswith("operator")),
        "operator": str(perm or "").startswith("operator"),
        "path_params": "{" in op.path,
        "input": bool(op.params) or "requestBody" in op.op,
        "body": "requestBody" in op.op,
    }.get(when, False)


def _common(sp: S.Spec, op: S.Operation, status: int, code: str | None) -> bool:
    for r in sp.common_rules:
        whens = r.get("when") or ["always"]
        whens = [whens] if isinstance(whens, str) else whens
        if int(r.get("status", 0)) == status and code in (r.get("codes") or []) and all(_cond(sp, op, w) for w in whens):
            return True
    return False


def check_exchange(sp: S.Spec, ex: recorder.Exchange) -> tuple[str, list[tuple[str, str]]]:
    """-> (Operationsschlüssel, [(art, detail)])"""
    issues: list[tuple[str, str]] = []
    if ex.method == "OPTIONS":
        return "", []                # CORS-Vorabanfrage (Formulare), kein Teil des Vertrags
    if ex.method == "HEAD" and ex.status == 405:
        return "", []                # HEAD auf eine reine GET-Route: Probe, kein Vertragsgegenstand
    op = sp.find("GET" if ex.method == "HEAD" else ex.method, ex.path)   # HEAD wie GET
    body = None
    if ex.resp_body and _is_json(ex.resp_type) and not ex.truncated:
        try:
            body = json.loads(ex.resp_body)
        except ValueError:
            issues.append(("json", "Antwort als JSON gekennzeichnet, aber kein gültiges JSON"))
    code = body.get("error") if isinstance(body, dict) and ex.status >= 400 else None
    if op is None:
        if ex.status in (404, 405) and (code in (None, "not_found")):
            return "", []            # Probe auf unbekannten Pfad / falsche Methode – gewollt
        return f"<nicht im Vertrag> {ex.method} {ex.path}", [("operation", f"Pfad/Methode nicht dokumentiert (Status {ex.status})")]

    # Fehlerformat und Katalog
    if ex.status >= 400 and body is not None:
        if "ErrorBody" in ((sp.doc.get("components") or {}).get("schemas") or {}):
            for e in sp.schema_errors("#/components/schemas/ErrorBody", body):
                if not e.startswith("error: "):          # unbekannter Code: eigene Meldung (error-code) unten
                    issues.append(("error-format", e))
        elif not (isinstance(body, dict) and isinstance(body.get("error"), str)):
            issues.append(("error-format", "Fehlerantwort ohne { error: string }"))
    if code is not None and sp.error_codes() and code not in sp.error_codes():
        issues.append(("error-code", f"Fehlercode '{code}' nicht im Katalog (components.schemas.ErrorCode)"))

    key, resp = op.response_for(ex.status)
    if key is None:
        if not (ex.status >= 400 and _common(sp, op, ex.status, code)):
            issues.append(("status", f"Status {ex.status}{' ' + code if code else ''} nicht dokumentiert"))
        return op.key, issues

    # Inhalt der Antwort
    if ex.status != 204 and ex.resp_body and not ex.truncated:
        content = (resp or {}).get("content") or {}
        if not content:
            if not (ex.status >= 400 and body is not None):   # Fehlerkörper sind über ErrorBody beschrieben
                issues.append(("content", f"{key}: Antwort hat Inhalt ({_base(ex.resp_type) or '?'}), Vertrag beschreibt keinen"))
        else:
            media = _media_match(content, ex.resp_type)
            if media is None:
                issues.append(("content-type", f"{key}: Medientyp {_base(ex.resp_type) or '?'} nicht dokumentiert ({', '.join(content)})"))
            elif body is not None and _is_json(media):
                ptr = op.response_pointer(key, media)
                if ptr is None:
                    issues.append(("schema", f"{key}: kein Schema für {media}"))
                else:
                    for e in sp.schema_errors(ptr, body):
                        issues.append(("schema", f"{key}: {e}"))

    # Anfrage (nur angenommene: 2xx) – findet Felder, die der Server akzeptiert, der Vertrag aber anders beschreibt
    if 200 <= ex.status < 300 and ex.req_body and _is_json(ex.req_type):
        try:
            rq = json.loads(ex.req_body)
        except ValueError:
            rq = None
        if rq is not None:
            ptr = op.request_pointer("application/json")
            if ptr is None:
                if rq not in ({}, None):
                    issues.append(("request", "JSON-Anfrage angenommen, aber kein requestBody (application/json) dokumentiert"))
            else:
                for e in sp.schema_errors(ptr, rq):
                    issues.append(("request", e))
    return op.key, issues


def build_report(sp: S.Spec, exchanges: list[recorder.Exchange]) -> tuple[str, int, dict]:
    found: dict[str, dict[tuple[str, str], list]] = defaultdict(dict)
    seen_ops = set()
    for ex in exchanges:
        if ex.path in IGNORE_PATHS:          # nicht geprüft, zählt aber als aufgerufen (Abdeckung)
            k = check_exchange(sp, ex)[0]
            if k:
                seen_ops.add(k)
            continue
        key, issues = check_exchange(sp, ex)
        if key:
            seen_ops.add(key)
        for kind, detail in issues:
            ent = found[key].setdefault((kind, detail), [0, ex.test])
            ent[0] += 1
    total = sum(len(v) for v in found.values())
    all_ops = {o.key for o in sp.ops}
    lines = [f"Laufzeitprüfung: {len(exchanges)} Aufrufe, {len(seen_ops & all_ops)}/{len(all_ops)} Operationen genutzt, "
             f"{total} Abweichungen in {len(found)} Operationen{' (STRICT)' if S.strict() else ''}"]
    for key in sorted(found):
        lines.append(f"  {key}")
        for (kind, detail), (n, test) in sorted(found[key].items()):
            lines.append(f"    - [{kind}] {detail}  ({n}×, z. B. {test})")
    unused = sorted(all_ops - seen_ops)
    if unused:
        lines.append(f"  Nicht durch Tests abgedeckte Operationen ({len(unused)}): " + ", ".join(unused))
    return "\n".join(lines), total, found


def test_recorded_exchanges_match_contract():
    sp = S.load()
    if sp is None:
        pytest.skip(S.SKIP_REASON)
    if sp.errors:
        recorder.REPORTS["runtime"] = "Laufzeitprüfung übersprungen – Vertrag fehlerhaft:\n  " + "\n  ".join(sp.errors)
        if S.strict():
            pytest.fail("Vertrag lässt sich nicht zusammenführen: " + "; ".join(sp.errors[:5]))
        return
    exchanges = list(recorder.EXCHANGES)
    text, total, _ = build_report(sp, exchanges)
    recorder.REPORTS["runtime"] = text
    if S.strict() and total:
        pytest.fail(f"{total} Abweichungen zwischen Antworten und Vertrag (Bericht am Ende der Ausgabe)", pytrace=False)
    # Vollständige Abdeckung (nur bei vollen Läufen: Deploy und CI setzen CONTRACT_COVERAGE=1): jede Vertragsoperation
    # muss von mindestens einem Test tatsächlich aufgerufen worden sein.
    if os.environ.get("CONTRACT_COVERAGE") == "1":
        seen = {key for key in (check_exchange(sp, ex)[0] for ex in exchanges) if key}   # auch ignorierte Pfade zählen als aufgerufen
        unused = sorted({o.key for o in sp.ops} - seen)
        if unused:
            pytest.fail(f"{len(unused)} Vertragsoperationen ohne Testaufruf: " + ", ".join(unused), pytrace=False)
