"""Bündelt api/openapi.yaml + api/fragments/*.yaml zu EINER eigenständigen OpenAPI-3.1-Datei (für Lovable).

    python3 tools/apibundle.py [api-verzeichnis] [revision] > ryhcc-mail-openapi.yaml

Regeln: Pfade und Komponenten werden zusammengeführt; doppelte Pfad+Methode oder gleichnamige, aber unterschiedliche
Komponenten sind Fehler (Abbruch). Verweise auf andere Dateien (`openapi.yaml#/…`, `./x.yaml#/…`) werden lokal (`#/…`).
Am Ende wird geprüft, dass jeder lokale $ref auflösbar ist.
"""
import pathlib
import re
import sys

import yaml

api = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "api")
rev = sys.argv[2] if len(sys.argv) > 2 else ""
ver = (api / "VERSION").read_text().strip() if (api / "VERSION").exists() else "2.1.0"


class Yaml12Loader(yaml.SafeLoader):
    """Wie js-yaml/YAML 1.2: nur true/false sind Wahrheitswerte (yes/no/on/off bleiben Zeichenketten)."""


Yaml12Loader.yaml_implicit_resolvers = {k: [r for r in v if r[0] != "tag:yaml.org,2002:bool"]
                                        for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}
Yaml12Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                                   list("tTfF"))


def load(p):
    try:
        return yaml.load(p.read_text(encoding="utf-8"), Loader=Yaml12Loader)
    except yaml.YAMLError as e:
        sys.stderr.write(f"{p}: kein gültiges YAML: {e}\n")
        sys.exit(1)


def localize(o):
    if isinstance(o, dict):
        return {k: (re.sub(r"^[^#]+#", "#", v) if k == "$ref" and isinstance(v, str) else localize(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [localize(x) for x in o]
    return o


main = localize(load(api / "openapi.yaml"))
frags = sorted((api / "fragments").glob("*.yaml"))
errors = []
main.setdefault("paths", {})
main.setdefault("components", {})
tags = {t["name"]: t for t in main.get("tags", [])}
for f in frags:
    d = localize(load(f))
    for p, item in (d.get("paths") or {}).items():
        tgt = main["paths"].setdefault(p, {})
        for k, v in item.items():
            if k in tgt and tgt[k] != v:
                errors.append(f"{f.name}: {p} {k} doppelt")
            tgt[k] = v
    for sec, comps in (d.get("components") or {}).items():
        dst = main["components"].setdefault(sec, {})
        for n, v in comps.items():
            if n in dst and dst[n] != v:
                errors.append(f"{f.name}: components.{sec}.{n} kollidiert")
            dst[n] = v
    for t in d.get("tags", []) or []:
        tags.setdefault(t["name"], t)
if tags:
    main["tags"] = list(tags.values())
main["info"]["version"] = ver
main["info"]["x-generated-from"] = {"revision": rev, "fragments": [f.name for f in frags]}
main["info"]["description"] = (main["info"].get("description") or "") + (
    "\n\nGebündelte, verbindliche Fassung (openapi.yaml + alle Fragmente). Fachliche Hinweise der einzelnen Bereiche stehen "
    "in den Beschreibungen der Operationen; Funktionsstand je Bereich in features.json.\n")


STATUS_TEXT = {"200": "OK", "201": "Angelegt", "202": "Angenommen", "204": "Ohne Inhalt", "302": "Weiterleitung",
               "400": "Ungültige Anfrage", "401": "Nicht angemeldet", "403": "Verboten", "404": "Nicht gefunden",
               "409": "Konflikt", "413": "Zu groß", "415": "Falscher Medientyp", "422": "Ungültige Eingabe",
               "429": "Zu viele Anfragen", "503": "Nicht verfügbar"}


def normalize(spec):
    """Pflichtfelder von OpenAPI 3.1 ergänzen, die in den Quelldateien der Kürze halber fehlen (Antwort-description)."""
    for path, item in spec["paths"].items():
        # Öffentliche Seiten (x-permission: public) brauchen keine Sitzung – sonst erbten sie die globale security
        for k, op in item.items():
            if k in ("get", "post", "put", "patch", "delete") and isinstance(op, dict) \
                    and op.get("x-permission") == "public" and "security" not in op:
                op["security"] = []
        # Pfadparameter, die in der Quelle nicht deklariert sind, als Zeichenkette ergänzen (Pflicht in OpenAPI)
        names = re.findall(r"\{([^}]+)\}", path)
        declared = {x.get("name") for x in item.get("parameters", []) if isinstance(x, dict) and x.get("in") == "path"}
        for k, op in item.items():
            if k in ("get", "post", "put", "patch", "delete") and isinstance(op, dict):
                have = declared | {x.get("name") for x in op.get("parameters", []) if isinstance(x, dict) and x.get("in") == "path"}
                have |= {"__ref__" for x in op.get("parameters", []) + item.get("parameters", []) if isinstance(x, dict) and "$ref" in x}
                missing = [n for n in names if n not in have]
                if missing and "__ref__" not in have:
                    op.setdefault("parameters", [])
                    op["parameters"] += [{"name": n, "in": "path", "required": True, "schema": {"type": "string"}} for n in missing]
        for k, op in item.items():
            if k in ("get", "post", "put", "patch", "delete") and isinstance(op, dict):
                for code, r in (op.get("responses") or {}).items():
                    if isinstance(r, dict) and "$ref" not in r and "description" not in r:
                        r["description"] = STATUS_TEXT.get(str(code), "Antwort")


normalize(main)


def refs(o):
    if isinstance(o, dict):
        for k, v in o.items():
            if k == "$ref" and isinstance(v, str):
                yield v
            else:
                yield from refs(v)
    elif isinstance(o, list):
        for x in o:
            yield from refs(x)


for r in set(refs(main)):
    if not r.startswith("#/"):
        errors.append(f"externer Verweis {r}")
        continue
    node = main
    for part in r[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            errors.append(f"unaufgelöst {r}")
            break
        node = node[part]
if errors:
    sys.stderr.write("\n".join(sorted(set(errors))) + "\n")
    sys.exit(1)
yaml.safe_dump(main, sys.stdout, sort_keys=False, allow_unicode=True, width=120)
