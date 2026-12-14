#!/usr/bin/env node
// Vergleicht zwei gebündelte Verträge semantisch (YAML 1.2, Schlüsselreihenfolge egal). Ignoriert nur Erzeugungs-Metadaten
// (info.x-generated-from, info.x-generated-at) und die Reihenfolge von tags. Ausgabe: Unterschiede mit JSON-Pfad; Exit 1 bei Abweichung.
//   node tools/bundlecompare.js a.yaml b.yaml
"use strict";
const fs = require("fs");
const yaml = require("./vendor/js-yaml.js");
const [a, b] = process.argv.slice(2).map(f => yaml.load(fs.readFileSync(f, "utf8")));
for (const d of [a, b]) {
  if (d.info) { delete d.info["x-generated-from"]; delete d.info["x-generated-at"]; }
  if (Array.isArray(d.tags)) d.tags.sort((x, y) => String(x.name).localeCompare(String(y.name)));
}
const diffs = [];
const esc = k => String(k).replace(/~/g, "~0").replace(/\//g, "~1");
function cmp(x, y, p) {
  if (diffs.length > 200) return;
  if (x === y) return;
  const tx = Array.isArray(x) ? "array" : x === null ? "null" : typeof x, ty = Array.isArray(y) ? "array" : y === null ? "null" : typeof y;
  if (tx !== ty) return diffs.push(`${p || "/"}: ${tx} ≠ ${ty} (${JSON.stringify(x)?.slice(0, 80)} | ${JSON.stringify(y)?.slice(0, 80)})`);
  if (tx === "array") {
    if (x.length !== y.length) diffs.push(`${p}: Länge ${x.length} ≠ ${y.length}`);
    for (let i = 0; i < Math.min(x.length, y.length); i++) cmp(x[i], y[i], `${p}/${i}`);
    return;
  }
  if (tx === "object") {
    for (const k of new Set([...Object.keys(x), ...Object.keys(y)])) {
      if (!(k in x)) diffs.push(`${p}/${esc(k)}: fehlt in A`);
      else if (!(k in y)) diffs.push(`${p}/${esc(k)}: fehlt in B`);
      else cmp(x[k], y[k], `${p}/${esc(k)}`);
    }
    return;
  }
  diffs.push(`${p}: ${JSON.stringify(x)?.slice(0, 80)} ≠ ${JSON.stringify(y)?.slice(0, 80)}`);
}
cmp(a, b, "");
if (diffs.length) {
  console.log(`Bündel unterscheiden sich (${diffs.length}${diffs.length > 200 ? "+" : ""}):`);
  for (const d of diffs.slice(0, 200)) console.log("  - " + d);
  process.exit(1);
}
console.log("Bündel semantisch identisch.");
