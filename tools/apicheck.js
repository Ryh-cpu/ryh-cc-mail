// Vergleicht die tatsächlich registrierten Routen (JSON von stdin: [[path,[methods]],...]) mit dem zusammengeführten Vertrag
// (api/openapi.yaml + api/fragments/*.yaml, echter YAML-Parser über tools/apilib.js).
// Ausgabe: fehlend im Vertrag / im Vertrag, aber nicht implementiert, Zusammenführungsfehler. Exit 1 bei Abweichung.
const fs = require("fs");
const L = require("./apilib.js");
const { spec, errors, origin } = L.loadSpec();
const norm = p => p.replace(/\{[^}]+\}/g, "{}");
const inSpec = new Map(); // "METHOD /pfad/{}" -> datei
for (const o of L.operations(spec)) inSpec.set(o.method + " " + norm(o.path), origin.get(`${o.method} ${o.path}`) || "?");
const routes = JSON.parse(fs.readFileSync(0, "utf8"));
const impl = new Set();
for (const [p, ms] of routes) for (const m of ms) impl.add(m + " " + norm(p));
const ignore = new Set(["GET /healthz"]);
const missing = [...impl].filter(k => !inSpec.has(k) && !ignore.has(k)).sort();
const extra = [...inSpec.keys()].filter(k => !impl.has(k)).sort();
console.log(`implementiert: ${impl.size}, im Vertrag: ${inSpec.size}`);
if (errors.length) { console.log(`\nFehler beim Zusammenführen (${errors.length}):`); errors.forEach(e => console.log("  " + e)); }
console.log(`\nNicht im Vertrag (${missing.length}):`); missing.forEach(k => console.log("  " + k));
console.log(`\nIm Vertrag, aber nicht implementiert (${extra.length}):`); extra.forEach(k => console.log("  " + k + "   [" + inSpec.get(k) + "]"));
process.exit(missing.length || extra.length || errors.length ? 1 : 0);
