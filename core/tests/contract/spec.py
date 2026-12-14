"""Vertrag laden (api/openapi.yaml + api/fragments/*.yaml), zusammenführen wie tools/apilib.js, Operationen finden,
Schemas mit JSON Schema 2020-12 (OpenAPI 3.1) prüfen.

Der Vertrag liegt nicht im Image (Build-Kontext core/): deploy/test.sh bindet api/ schreibgeschützt unter /spec ein
(CCM_SPEC_DIR überschreibt). Fehlt er, überspringen die Vertragstests mit einem klaren Hinweis."""
from __future__ import annotations

import json
import os
import pathlib
import re
from functools import lru_cache

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
COMPONENT_KINDS = ("schemas", "responses", "parameters", "examples", "requestBodies", "headers", "securitySchemes", "links",
                   "callbacks", "pathItems")
SKIP_REASON = "Vertrag nicht verfügbar: /spec fehlt (deploy/test.sh bindet api/ ein; lokal CCM_SPEC_DIR=<repo>/api setzen)"


def spec_dir() -> pathlib.Path | None:
    p = pathlib.Path(os.environ.get("CCM_SPEC_DIR", "/spec"))
    return p if (p / "openapi.yaml").is_file() else None


def strict() -> bool:
    return os.environ.get("CONTRACT_STRICT", "") == "1"


def _stable(v) -> str:
    return json.dumps(v, sort_keys=True, default=str)


def _localize(node):
    if isinstance(node, list):
        return [_localize(x) for x in node]
    if isinstance(node, dict):
        return {k: ("#" + v.split("#", 1)[1] if k == "$ref" and isinstance(v, str) and "#" in v and not v.startswith("#")
                    else _localize(v)) for k, v in node.items()}
    return node


class Spec:
    def __init__(self, doc: dict, errors: list[str], origin: dict[str, str]):
        self.doc, self.errors, self.origin = doc, errors, origin
        self.ops: list[Operation] = []
        for p, item in (doc.get("paths") or {}).items():
            for m in METHODS:
                if isinstance(item, dict) and isinstance(item.get(m), dict):
                    self.ops.append(Operation(self, m.upper(), p, item, item[m]))
        # spezifischere Pfade zuerst (mehr feste Zeichen, weniger Parameter)
        self._match_order = sorted(self.ops, key=lambda o: (-o.literal_len, o.param_count))

    def resolve(self, ref: str):
        if not ref.startswith("#"):
            return None
        cur = self.doc
        for raw in [x for x in ref[1:].split("/") if x]:
            k = raw.replace("~1", "/").replace("~0", "~")
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return cur

    def deref(self, node):
        seen = set()
        while isinstance(node, dict) and isinstance(node.get("$ref"), str):
            if node["$ref"] in seen:
                return {}
            seen.add(node["$ref"])
            node = self.resolve(node["$ref"])
        return node

    def find(self, method: str, path: str):
        for o in self._match_order:
            if o.method == method and o.regex.fullmatch(path):
                return o
        return None

    def path_known(self, path: str) -> bool:
        return any(o.regex.fullmatch(path) for o in self.ops)

    @property
    def common_rules(self) -> list[dict]:
        return ((self.doc.get("x-common-responses") or {}).get("rules")) or []

    @lru_cache(maxsize=None)  # noqa: B019 – Spec lebt eine Sitzung lang
    def error_codes(self) -> dict:
        ec = ((self.doc.get("components") or {}).get("schemas") or {}).get("ErrorCode") or {}
        return {c: (ec.get("x-error-codes") or {}).get(c, {}) for c in ec.get("enum") or []}

    # ---- JSON Schema
    @lru_cache(maxsize=None)  # noqa: B019
    def _registry(self):
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012
        return Registry().with_resource("urn:ccm-spec", Resource(contents=self.doc, specification=DRAFT202012))

    def validator(self, pointer: str):
        """Validator für das Schema an JSON-Pointer `pointer` (z. B. '#/components/schemas/X') im zusammengeführten Dokument."""
        from jsonschema import Draft202012Validator
        return Draft202012Validator({"$ref": "urn:ccm-spec" + pointer}, registry=self._registry())

    def schema_errors(self, pointer: str, value, limit: int = 3) -> list[str]:
        v = self.validator(pointer)
        out = []
        for e in sorted(v.iter_errors(value), key=lambda e: list(e.absolute_path))[:limit]:
            loc = "/".join(str(x) for x in e.absolute_path) or "<root>"
            msg = e.message if len(e.message) < 200 else e.message[:200] + "…"
            out.append(f"{loc}: {msg}")
        return out


def _esc(s: str) -> str:
    return s.replace("~", "~0").replace("/", "~1")


class Operation:
    def __init__(self, spec: Spec, method: str, path: str, item: dict, op: dict):
        self.spec, self.method, self.path, self.item, self.op = spec, method, path, item, op
        self.key = f"{method} {path}"
        rx, lit, n = "", 0, 0
        for part in re.split(r"(\{[^}]+\})", path):
            if part.startswith("{"):
                rx += r"[^/]+"
                n += 1
            else:
                rx += re.escape(part)
                lit += len(part)
        self.regex, self.literal_len, self.param_count = re.compile(rx), lit, n
        self.pointer = f"#/paths/{_esc(path)}/{method.lower()}"

    @property
    def params(self) -> list[dict]:
        out = {}
        for p in list(self.item.get("parameters") or []) + list(self.op.get("parameters") or []):
            d = self.spec.deref(p)
            if isinstance(d, dict) and d.get("name"):
                out[(d.get("in"), d["name"])] = d
        return list(out.values())

    @property
    def security(self):
        return self.op["security"] if "security" in self.op else self.spec.doc.get("security") or []

    @property
    def permission(self):
        return self.op.get("x-permission")

    def responses(self) -> dict:
        return self.op.get("responses") or {}

    def response_for(self, status: int):
        """(Schlüssel, Antwortobjekt) für den Status oder (None, None)."""
        rs = self.responses()
        for key in (str(status), f"{str(status)[0]}XX", f"{str(status)[0]}xx", "default"):
            if key in rs:
                return key, self.spec.deref(rs[key]) or {}
        return None, None

    def response_pointer(self, key: str, media: str) -> str | None:
        r = self.responses().get(key)
        base = f"{self.pointer}/responses/{_esc(key)}"
        while isinstance(r, dict) and "$ref" in r:   # Antwort per $ref (components/responses/X)
            base, r = r["$ref"], self.spec.resolve(r["$ref"])
        if not isinstance(r, dict) or media not in (r.get("content") or {}):
            return None
        if "schema" not in r["content"][media]:
            return None
        return f"{base}/content/{_esc(media)}/schema"

    def request_pointer(self, media: str) -> str | None:
        rb = self.op.get("requestBody")
        base = f"{self.pointer}/requestBody"
        while isinstance(rb, dict) and "$ref" in rb:
            base, rb = rb["$ref"], self.spec.resolve(rb["$ref"])
        if not isinstance(rb, dict) or media not in (rb.get("content") or {}) or "schema" not in rb["content"][media]:
            return None
        return f"{base}/content/{_esc(media)}/schema"

    def request_media(self) -> list[str]:
        rb = self.spec.deref(self.op.get("requestBody")) or {}
        return list((rb.get("content") or {}).keys())


def merge(files: list[tuple[str, dict]], version: str | None = None) -> Spec:
    errors, origin, comp_origin = [], {}, {}
    doc: dict | None = None
    for name, d in files:
        d = _localize(d or {})
        if doc is None:
            doc = {**d, "paths": {}, "components": {}, "tags": []}
        for t in d.get("tags") or []:
            if not any(x.get("name") == t.get("name") for x in doc["tags"]):
                doc["tags"].append(t)
        # wie tools/apilib.js: ohne eigene Angabe gilt die Sitzungspflicht des Kerns; ohne Anmeldung nur x-permission: public
        frag_sec = d["security"] if "security" in d else None
        sec_differs = frag_sec is not None and _stable(frag_sec) != _stable(doc.get("security") or [])
        for p, item in (d.get("paths") or {}).items():
            tgt = doc["paths"].setdefault(p, {})
            for k, v in (item or {}).items():
                if k in METHODS:
                    key = f"{k.upper()} {p}"
                    if k in tgt:
                        errors.append(f"Operation doppelt: {key} in {origin[key]} und {name}")
                        continue
                    if isinstance(v, dict) and "security" not in v and v.get("x-permission") == "public":
                        v = {**v, "security": []}
                    elif sec_differs and isinstance(v, dict) and "security" not in v:
                        v = {**v, "security": frag_sec}
                    tgt[k] = v
                    origin[key] = name
                elif k == "parameters":
                    if "parameters" in tgt and _stable(tgt["parameters"]) != _stable(v):
                        errors.append(f"Pfad-Parameter von {p} unterschiedlich in {name}")
                    tgt["parameters"] = v
                else:
                    tgt.setdefault(k, v)
        for kind in COMPONENT_KINDS:
            for cname, v in ((d.get("components") or {}).get(kind) or {}).items():
                dst = doc["components"].setdefault(kind, {})
                ck = f"{kind}/{cname}"
                if cname in dst:
                    if _stable(dst[cname]) != _stable(v):
                        errors.append(f"Namenskollision components.{kind}.{cname}: {comp_origin[ck]} ≠ {name}")
                    continue
                dst[cname] = v
                comp_origin[ck] = name
    doc = doc or {"openapi": "3.1.0", "paths": {}, "components": {}}
    if version:
        doc["info"] = {**(doc.get("info") or {}), "version": version}
    sp = Spec(doc, errors, origin)
    for ref in sorted(_refs(doc)):
        if sp.resolve(ref) is None:
            errors.append(f"$ref nicht auflösbar: {ref}")
    return sp


def _refs(node, out=None) -> set:
    out = set() if out is None else out
    if isinstance(node, list):
        for x in node:
            _refs(x, out)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                out.add(v)
            else:
                _refs(v, out)
    return out


_cache: dict = {}


def load() -> Spec | None:
    d = spec_dir()
    if d is None:
        return None
    if d not in _cache:
        import yaml

        class _Loader(yaml.SafeLoader):
            """YAML 1.2 wie js-yaml (tools/): nur true/false sind Wahrheitswerte (nicht on/off/yes/no), keine Datumswandlung."""
        _Loader.yaml_implicit_resolvers = {
            k: [(t, r) for t, r in v if t not in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:timestamp")]
            for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
        _Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF"))
        files = []
        for f in [d / "openapi.yaml", *sorted((d / "fragments").glob("*.yaml"))]:
            try:
                files.append((str(f.relative_to(d)), yaml.load(f.read_text(encoding="utf-8"), Loader=_Loader)))
            except yaml.YAMLError as e:
                files.append((str(f.relative_to(d)), {}))
                _cache.setdefault("_yaml_errors", []).append(f"{f.name}: YAML-Fehler: {str(e).splitlines()[0]}")
        ver = (d / "VERSION").read_text().strip() if (d / "VERSION").is_file() else None
        sp = merge(files, ver)
        sp.errors[:0] = _cache.pop("_yaml_errors", [])
        _cache[d] = sp
    return _cache[d]
