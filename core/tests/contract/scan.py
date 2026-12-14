"""Statische Analyse (AST) der API-Module für den Vertrag:
- je Route: Rechteprüfungen (need(c, "...")), Sitzung (ctx), Betreiber (_op), Tarif-Funktionen (ccm.org_feature, _feature(..., "key"),
  ai_plan_allowed), Sicherheits-/Einwilligungs-Schranken (über die Fehlercodes, die im Aufrufgraphen ausgelöst werden).
  Der Aufrufgraph folgt Funktionen des Pakets ccm (außer ccm.db/ccm.security) über Modulgrenzen; need() in if/for/except/
  bool-Ausdrücken oder in so aufgerufenen Hilfen gilt als bedingt.
- gesamt: alle Fehlercodes, die die API ausgeben kann (Fail/AIError/_jerr, {"error": ...}, *STATUS/CODES-Tabellen,
  ccm.fail('...') in core/sql) – Grundlage für den Fehlercode-Katalog (api/fragments/errors.yaml).
Prüft nur, was im Python-Code sichtbar ist; Prüfungen in SQL-Funktionen werden im Vertrag mit x-enforced-in-db erklärt."""
from __future__ import annotations

import ast
import inspect
import pathlib
import re
import sys
import types
from collections import defaultdict
from dataclasses import dataclass, field

CCM = pathlib.Path(__file__).resolve().parents[2] / "ccm"
SQL = pathlib.Path(__file__).resolve().parents[2] / "sql"
NO_FOLLOW = {"ccm.db", "ccm.security"}

# Fehlercode -> Schranke (x-gates). Tarif-Funktionen laufen über x-feature.
GATE_CODES = {
    "sending_locked": "sending_mode", "marketing_locked": "marketing_enabled", "requires_double_opt_in": "consent",
    "mfa_required": "operator_mfa", "ai_disabled": "ai_consent", "ai_confirmation_required": "ai_consent",
    "ai_feature_not_allowed": "ai_consent", "ai_mail_content_not_allowed": "ai_consent", "not_available_yet": "inbox_enabled",
    "attachments_unavailable": "attachments_scanner", "org_paused": "org_active", "external_forwarding_disabled": "external_forwarding",
    "tracking_legal_basis_required": "tracking_legal_basis", "legal_info_missing": "legal_info",
}
FEATURE_SQL = re.compile(r"(?:org|cplus)_feature\(\s*[%\w.$]+\s*,\s*'(\w+)'\s*\)")
FEATURE_HELPER = re.compile(r"org_feature\(\s*%s\s*,\s*%s\s*\)")
SPECIAL_FEATURES = {"ai_plan_allowed": "ai"}
SQL_FUNC = re.compile(r"CREATE (?:OR REPLACE )?FUNCTION ccm\.(\w+)\s*\(.*?\$(\w*)\$(.*?)\$\2\$", re.S)
SQL_CALL = re.compile(r"\bccm\.(\w+)\s*\(")
_sql_index: dict | None = None


def sql_index() -> dict:
    """SQL-Funktion -> (Fehlercodes, Tarif-Funktionen), transitiv über aufgerufene ccm.*-Funktionen (letzte Definition gilt)."""
    global _sql_index
    if _sql_index is None:
        raw = {}
        for f in sorted(SQL.glob("*.sql")):
            for m in SQL_FUNC.finditer(f.read_text(encoding="utf-8")):
                body = m.group(3)
                raw[m.group(1)] = (set(re.findall(r"ccm\.fail\(\s*'(\w+)'", body)), set(FEATURE_SQL.findall(body)),
                                   set(SQL_CALL.findall(body)) - {m.group(1)})
        idx = {}
        for name in raw:
            codes, feats, seen, todo = set(), set(), set(), [name]
            while todo:
                n = todo.pop()
                if n in seen or n not in raw:
                    continue
                seen.add(n)
                codes |= raw[n][0]
                feats |= raw[n][1]
                todo += list(raw[n][2])
            idx[name] = (codes, feats)
        _sql_index = idx
    return _sql_index


@dataclass
class Facts:
    perms: dict = field(default_factory=dict)          # permission -> bedingt? (False schlägt True)
    dynamic_need: bool = False
    ctx: bool = False
    operator: bool = False
    operator_write: bool = False
    features: set = field(default_factory=set)
    codes: dict = field(default_factory=lambda: defaultdict(set))   # code -> {status|None}
    sql_calls: set = field(default_factory=set)

    def add_perm(self, p: str, cond: bool):
        self.perms[p] = self.perms.get(p, True) and cond

    @property
    def gates(self) -> set:
        return {GATE_CODES[c] for c in self.codes if c in GATE_CODES}

    def permission(self):
        unc = sorted(p for p, c in self.perms.items() if not c)
        if unc:
            return unc[0] if len(unc) == 1 else unc
        if self.operator:
            return "operator_admin" if self.operator_write else "operator"
        return "session" if self.ctx else "public"

    def conditional(self) -> list[str]:
        return sorted(p for p, c in self.perms.items() if c)


_ast_cache: dict = {}


def _tree(mod) -> ast.Module:
    if mod.__name__ not in _ast_cache:
        _ast_cache[mod.__name__] = ast.parse(inspect.getsource(mod))
    return _ast_cache[mod.__name__]


def func_node(fn):
    fn = inspect.unwrap(fn)
    code = getattr(fn, "__code__", None)
    mod = sys.modules.get(getattr(fn, "__module__", "") or "")
    if code is None or mod is None:
        return None, None
    for n in ast.walk(_tree(mod)):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == code.co_name and \
                (n.lineno == code.co_firstlineno or any(d.lineno == code.co_firstlineno for d in n.decorator_list)):
            return n, mod
    return None, None


def _name(call: ast.Call) -> str:
    f = call.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""


def _const(n, typ):
    if not isinstance(n, ast.Constant):
        return None
    v = n.value
    if typ is bool:
        return v if isinstance(v, bool) else None
    return v if isinstance(v, typ) and not isinstance(v, bool) else None


def _resolve(mod, func):
    """Aufgerufene Funktion des Pakets ccm (Name im Modul oder Modul.Attribut) oder None."""
    obj = None
    if isinstance(func, ast.Name):
        obj = getattr(mod, func.id, None)
    elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        base = getattr(mod, func.value.id, None)
        if isinstance(base, types.ModuleType):
            obj = getattr(base, func.attr, None)
    if obj is None:
        return None
    obj = inspect.unwrap(obj)
    if isinstance(obj, types.FunctionType) and (obj.__module__ or "").startswith("ccm") and obj.__module__ not in NO_FOLLOW:
        return obj
    return None


def _dict_keys(mod, n) -> dict:
    """Modulweite Tabelle code -> status (NAME[...] / NAME.get(...))."""
    if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name):
        d = getattr(mod, n.value.id, None)
    elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and isinstance(n.func.value, ast.Name):
        d = getattr(mod, n.func.value.id, None)
    else:
        return {}
    return {k: v for k, v in d.items() if isinstance(k, str)} if isinstance(d, dict) else {}


class _Walker:
    COND = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.BoolOp, ast.ExceptHandler, ast.Lambda,
            ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp, ast.FunctionDef, ast.AsyncFunctionDef, ast.Match)

    def __init__(self, facts: Facts):
        self.f = facts
        self.done: set = set()

    def function(self, fn, cond: bool):
        node, mod = func_node(fn)
        if node is None or (fn, cond) in self.done:
            return
        self.done.add((fn, cond))
        self.block(node.body, mod, cond)

    def block(self, stmts, mod, cond: bool):
        """Anweisungsfolge; nach `if …: return …` gilt der Rest als alternativer (bedingter) Zweig.
        Wächter mit raise ändern das nicht (Fehlerpfad)."""
        for st in stmts:
            self.visit(st, mod, cond)
            if isinstance(st, ast.If) and any(isinstance(x, ast.Return) for x in st.body + st.orelse):
                cond = True

    def visit(self, n, mod, cond: bool):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            for k in FEATURE_SQL.findall(n.value):
                self.f.features.add(k)
            for s, k in SPECIAL_FEATURES.items():
                if s in n.value:
                    self.f.features.add(k)
            for fn in SQL_CALL.findall(n.value):          # Prüfungen in aufgerufenen SQL-Funktionen
                codes, feats = sql_index().get(fn, (set(), set()))
                self.f.sql_calls.add(fn)
                for c in codes:
                    self.f.codes[c].add(None)
                self.f.features |= feats
        if isinstance(n, ast.Dict):
            for k, v in zip(n.keys, n.values):
                if _const(k, str) == "error" and _const(v, str):
                    self.f.codes[v.value].add(None)
        if isinstance(n, ast.Call):
            self.call(n, mod, cond)
        if isinstance(n, ast.Try):
            self.block(n.body, mod, cond)
            self.block(n.finalbody, mod, cond)
            for x in n.handlers:
                self.visit(x, mod, True)
            self.block(n.orelse, mod, True)
            return
        sub = cond or isinstance(n, self.COND)
        for fname, val in ast.iter_fields(n):
            c2 = cond if fname == "test" and isinstance(n, (ast.If, ast.While)) else sub   # Bedingung selbst läuft immer
            if isinstance(val, list) and val and isinstance(val[0], ast.stmt):
                self.block(val, mod, c2)
            elif isinstance(val, list):
                for x in val:
                    if isinstance(x, ast.AST):
                        self.visit(x, mod, c2)
            elif isinstance(val, ast.AST):
                self.visit(val, mod, c2)

    def call(self, n: ast.Call, mod, cond: bool):
        name, a = _name(n), n.args
        if name == "need":
            p = _const(a[1], str) if len(a) > 1 else None
            if p:
                self.f.add_perm(p, cond)
            else:
                self.f.dynamic_need = True
            return
        if name == "ctx":
            self.f.ctx = True
            return                       # Sitzung: über x-common-responses (401) beschrieben, nicht weiter verfolgen
        if name == "_op":
            self.f.operator = True
            w = (len(a) > 1 and _const(a[1], bool)) or any(k.arg == "write" and _const(k.value, bool) for k in n.keywords)
            self.f.operator_write |= bool(w)
        if name == "Fail" or name.endswith("Error"):
            st, code = (_const(a[0], int) if a else None), (a[1] if len(a) > 1 else None)
            if code is not None and _const(code, str):
                self.f.codes[code.value].add(st)
            elif code is not None and a:
                for k, v in _dict_keys(mod, a[0]).items():
                    self.f.codes[k].add(v)
        if name == "_jerr" and len(a) > 3 and _const(a[3], str):
            self.f.codes[a[3].value].add(_const(a[2], int))
        target = _resolve(mod, n.func)
        if target is not None:
            try:
                src = inspect.getsource(target)
            except (OSError, TypeError):
                src = ""
            if _is_feature_helper(target):
                for x in a:
                    if _const(x, str):
                        self.f.features.add(x.value)
            self.function(target, cond)


def _is_feature_helper(fn, depth: int = 0, _cache: dict = {}) -> bool:
    """Hilfsfunktion, deren String-Argument ein Tarifschlüssel ist: ruft ccm.org_feature(%s, %s) selbst auf oder – transitiv,
    bis Tiefe 3 – eine solche Hilfsfunktion (z. B. _need_feature → _feature → org_feature)."""
    if fn in _cache:
        return _cache[fn]
    try:
        src = inspect.getsource(fn)
    except (OSError, TypeError):
        return False
    hit = bool(FEATURE_HELPER.search(src))
    if not hit and depth < 3:
        g = getattr(fn, "__globals__", {})
        body = src.split(":", 1)[-1]
        for name in set(re.findall(r"\b([A-Za-z_]\w*)\(", body)):
            cand = g.get(name)
            if callable(cand) and cand is not fn and inspect.isfunction(cand) and _is_feature_helper(cand, depth + 1):
                hit = True
                break
    _cache[fn] = hit
    return hit


def route_facts(route) -> Facts:
    f = Facts()
    w = _Walker(f)
    for dep in getattr(route, "dependant", None).dependencies if getattr(route, "dependant", None) else []:
        if getattr(dep, "call", None) is not None and getattr(dep.call, "__name__", "") != "raw_body":
            w.function(dep.call, False)
    w.function(route.endpoint, False)
    return f


def api_routes(app):
    from fastapi.routing import APIRoute
    out = []
    for r in app.routes:
        if isinstance(r, APIRoute):
            for m in sorted(r.methods - {"HEAD", "OPTIONS"}):
                out.append((m, r.path, r))
    return out


# ------------------------------------------------------------------ Fehlercodes (gesamt)
def emitted_codes() -> dict[str, set]:
    """code -> {HTTP-Status} über alle API-Module und SQL-Migrationen."""
    codes: dict[str, set] = defaultdict(set)
    tables: dict[str, int] = {}
    for py in sorted(CCM.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                    and re.search(r"(STATUS|CODES)$", n.targets[0].id) and isinstance(n.value, ast.Dict):
                for k, v in zip(n.value.keys, n.value.values):
                    if _const(k, str) and _const(v, int):
                        codes[k.value].add(v.value)
                        tables.setdefault(k.value, v.value)
            if isinstance(n, ast.Dict) and n.keys and all(_const(k, int) for k in n.keys) and all(_const(v, str) for v in n.values):
                for k, v in zip(n.keys, n.values):          # z. B. Abbildung Starlette-Status -> Code
                    codes[v.value].add(k.value)
            if isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if _const(k, str) == "error" and _const(v, str):
                        codes[v.value].add(None)
            if isinstance(n, ast.Call):
                name, a = _name(n), n.args
                if (name == "Fail" or name.endswith("Error")) and len(a) > 1 and _const(a[1], str):
                    codes[a[1].value].add(_const(a[0], int))
                if name == "_jerr" and len(a) > 3 and _const(a[3], str):
                    codes[a[3].value].add(_const(a[2], int))
                if name == "JSONResponse" and a and isinstance(a[0], ast.Dict):
                    st = next((_const(k.value, int) for k in n.keywords if k.arg == "status_code"), None) \
                        or (_const(a[1], int) if len(a) > 1 else None)
                    for k, v in zip(a[0].keys, a[0].values):
                        if _const(k, str) == "error" and _const(v, str):
                            codes[v.value].add(st)
                if name == "get" and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Dict) \
                        and len(a) > 1 and _const(a[1], str):
                    codes[a[1].value].add(None)       # Standardcode einer Abbildung (…get(x, "error"))
    for f in sorted(SQL.glob("*.sql")):
        for code in re.findall(r"ccm\.fail\(\s*'(\w+)'", f.read_text(encoding="utf-8")):
            codes[code].add(tables.get(code, 400))
    return {k: {s for s in v if s is not None} or {None} for k, v in codes.items()}


def permission_catalogue() -> set[str]:
    """Alle Rechte aus INSERT INTO ccm.role_permissions in core/sql (Rolle owner hat alle)."""
    perms = set()
    for f in sorted(SQL.glob("*.sql")):
        for stmt in re.findall(r"INSERT INTO ccm\.role_permissions.*?;", f.read_text(encoding="utf-8"), re.S):
            perms |= set(re.findall(r"'([a-z_]+\.[a-z_]+)'", stmt))
    return perms
