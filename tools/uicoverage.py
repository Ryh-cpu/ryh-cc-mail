#!/usr/bin/env python3
"""Abdeckung der Oberfläche gegen den API-Vertrag prüfen (läuft auf dem Server, nur Standardbibliothek).

  python3 tools/uicoverage.py <vertrag.yaml-gebündelt als JSON> <web-src-Verzeichnis> [api-coverage.csv]

Ohne CSV: listet Operationen, deren Pfad im Quelltext nicht vorkommt.
Mit CSV (Lovable, docs/api-coverage.csv im Web-Repo): prüft
  - jede Vertragsoperation hat genau eine Zeile, keine unbekannten Zeilen,
  - status ∈ angebunden | indirekt | serverintern | nicht_erforderlich | blockiert,
  - angebunden/indirekt: die angegebene Fundstelle (Datei) existiert und enthält den Pfad (sonst Warnung, da Pfade
    dynamisch zusammengesetzt sein können – dann muss die Fundstelle den Aufbau zeigen),
  - serverintern nur für Seiten/Endpunkte, die der Server selbst ausliefert oder aufruft,
  - nicht_erforderlich und blockiert brauchen eine Begründung.
Ausgabe: Zusammenfassung und Befunde; Exit 1 bei Fehlern.
"""
from __future__ import annotations

import csv
import json
import os
import re
import sys

STATUS = {"angebunden", "indirekt", "serverintern", "nicht_erforderlich", "blockiert"}
SERVER_PAGES = re.compile(r"^/(u|c|e|t|o|p|pc|archive|f|brand|m|hooks)/|^/healthz$|^/auth/callback$|^/o/")
METHODS = ("get", "post", "put", "patch", "delete")


def ops(spec: dict):
    for p, d in spec["paths"].items():
        for m in METHODS:
            if m in d:
                o = d[m]
                yield m.upper(), p, (o.get("tags") or [""])[0], o.get("x-permission", "")


def load_src(root: str) -> dict[str, str]:
    out = {}
    for r, _, fs in os.walk(root):
        for f in fs:
            if f.endswith((".ts", ".tsx")) and f not in ("api-types.ts", "integration-map.ts", "api-contract-meta.ts"):
                fp = os.path.join(r, f)
                out[os.path.relpath(fp, os.path.dirname(root.rstrip("/")))] = open(fp, encoding="utf-8").read()
    return out


def literals(text: str) -> set[str]:
    plain = re.findall(r"[\"`'](/(?:api|auth|hooks)/[^\"`'\s]*)", text)
    bound = re.findall(r"(?:@op\s+|[\"`'])(?:GET|POST|PUT|PATCH|DELETE) (/(?:api|auth)/[^\"`'\s]+)", text)   # op="METHOD /pfad"
    return {re.sub(r"\$\{[^}]*\}", "X", x).split("?")[0].rstrip("/") for x in plain + bound}


def found(path: str, lits: set[str]) -> bool:
    rx = re.compile("^" + re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(path)) + "$")
    base = re.sub(r"/\{[^}]+\}$", "", path)
    return any(rx.match(l) for l in lits) or (base != path and base in lits)


def main() -> int:
    spec = json.load(open(sys.argv[1], encoding="utf-8"))
    src = load_src(sys.argv[2])
    all_lits = set().union(*(literals(t) for t in src.values()))
    contract = {(m, p): (tag, perm) for m, p, tag, perm in ops(spec)}
    if len(sys.argv) < 4 or not os.path.exists(sys.argv[3]):
        miss = [(m, p) for (m, p) in contract if not SERVER_PAGES.search(p) and not found(p, all_lits)]
        print(f"Vertrag {len(contract)} Operationen; im Quelltext nicht gefunden (ohne Serverseiten): {len(miss)}")
        for m, p in miss:
            print(f"  {m} {p}")
        return 0

    errors, warns, counts, seen = [], [], {s: 0 for s in STATUS}, set()
    with open(sys.argv[3], encoding="utf-8") as fh:
        for i, row in enumerate(csv.DictReader(fh), start=2):
            k = ((row.get("method") or "").upper().strip(), (row.get("path") or "").strip())
            st, where, why = (row.get("status") or "").strip(), (row.get("fundstelle") or "").strip(), (row.get("begruendung") or "").strip()
            if k not in contract:
                errors.append(f"Z{i}: {k[0]} {k[1]} nicht im Vertrag")
                continue
            if k in seen:
                errors.append(f"Z{i}: {k[0]} {k[1]} doppelt")
            seen.add(k)
            if st not in STATUS:
                errors.append(f"Z{i}: {k[0]} {k[1]} status '{st}' ungültig")
                continue
            counts[st] += 1
            if st in ("angebunden", "indirekt"):
                files = [f.strip().split(":")[0] for f in where.split(";") if f.strip()]
                if not files:
                    errors.append(f"Z{i}: {k[0]} {k[1]} {st} ohne Fundstelle")
                elif any(f not in src for f in files):
                    errors.append(f"Z{i}: {k[0]} {k[1]} Fundstelle fehlt: {[f for f in files if f not in src]}")
                elif not any(found(k[1], literals(src[f])) for f in files):
                    warns.append(f"Z{i}: {k[0]} {k[1]} Pfad nicht wörtlich in {files} (dynamisch? Aufbau prüfen)")
            elif st == "serverintern" and not SERVER_PAGES.search(k[1]):
                errors.append(f"Z{i}: {k[0]} {k[1]} ist keine Serverseite – serverintern nicht zulässig")
            elif st in ("nicht_erforderlich", "blockiert") and len(why) < 10:
                errors.append(f"Z{i}: {k[0]} {k[1]} {st} ohne Begründung")
    for k in contract:
        if k not in seen:
            errors.append(f"fehlt im Bericht: {k[0]} {k[1]}")
    print(f"Vertrag {len(contract)}; Bericht {len(seen)}; " + ", ".join(f"{s} {n}" for s, n in sorted(counts.items())))
    print(f"Fehler {len(errors)}, Warnungen {len(warns)}")
    for e in errors[:200]:
        print("  FEHLER", e)
    for w in warns[:200]:
        print("  WARNUNG", w)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
